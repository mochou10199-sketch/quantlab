"""HKEX board lots and instrument class, refreshed off the execution path."""
import io
import json
import re
import threading
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone

SOURCE='https://www.hkex.com.hk/eng/services/trading/securities/securitieslists/ListOfSecurities.xlsx'
NS={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}

def parse_workbook(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        strings=[''.join(t.text or '' for t in node.findall('.//s:t',NS)) for node in ET.fromstring(archive.read('xl/sharedStrings.xml'))]
        rows=[]
        for row in ET.fromstring(archive.read('xl/worksheets/sheet1.xml')).findall('.//s:row',NS):
            cells={}
            for cell in row.findall('s:c',NS):
                value=cell.find('s:v',NS);value=value.text if value is not None else ''
                if cell.get('t')=='s' and value:value=strings[int(value)]
                cells[re.sub(r'\d','',cell.get('r',''))]=value or ''
            rows.append(cells)
    match=re.search(r'Updated as at (\d{2}/\d{2}/\d{4})',' '.join(r.get('A','') for r in rows[:5]))
    if not match:raise ValueError('港交所证券资料缺少更新日期')
    asof=datetime.strptime(match[1],'%d/%m/%Y').date().isoformat()
    if not any(r.get('A')=='Stock Code' and r.get('E')=='Board Lot' and r.get('Q')=='Trading Currency' for r in rows[:5]):raise ValueError('港交所证券资料列定义改变')
    result=[]
    for row in rows:
        if not re.fullmatch(r'\d{5}',row.get('A','')):continue
        try:lot=int(row.get('E','').replace(',',''))
        except ValueError:continue
        result.append(dict(symbol=row['A'],name=row.get('B'),category=row.get('C'),boardLot=lot,stampDuty=row.get('H'),spreadTable=row.get('P','').strip(),currency=row.get('Q'),asOf=asof,sourceUrl=SOURCE))
    if len(result)<100:raise ValueError('港交所证券资料不完整')
    return result

def sync(store):
    request=urllib.request.Request(SOURCE,headers={'User-Agent':'QuantLab/1.0'})
    with urllib.request.urlopen(request,timeout=20) as response:rows=parse_workbook(response.read(12_000_000))
    stamp=datetime.now(timezone.utc).isoformat()
    # Replace atomically after successful parsing; failed downloads keep prior data.
    with store.db() as db:
        db.execute('DELETE FROM hk_instruments')
        db.executemany('INSERT INTO hk_instruments VALUES(?,?,?)',[(r['symbol'],json.dumps(r),stamp)for r in rows])
    return len(rows)

def start(store,stop):
    def work():
        while not stop.is_set():
            try:sync(store)
            except Exception:pass
            stop.wait(3600)
    threading.Thread(target=work,daemon=True).start()
