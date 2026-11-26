"""Account-scoped change notifications. Financial values stay in authenticated APIs."""
import threading
import time

class PaperEvents:
    def __init__(self):
        self.condition=threading.Condition();self.versions={}
    def publish(self,tenant,account):
        with self.condition:
            key=(tenant,account);self.versions[key]=self.versions.get(key,0)+1
            self.condition.notify_all()
    def wait(self,tenant,account,previous,timeout=10):
        key=(tenant,account)
        with self.condition:
            self.condition.wait_for(lambda:self.versions.get(key,0)!=previous,timeout)
            return self.versions.get(key,0)
    def stream(self,handler,tenant,account,stop):
        handler.send_response(200)
        handler.send_header('Content-Type','text/event-stream; charset=utf-8')
        handler.send_header('Cache-Control','no-store')
        handler.send_header('X-Content-Type-Options','nosniff')
        handler.end_headers()
        with self.condition:version=self.versions.get((tenant,account),0)
        # Reconnect periodically so cookies, session revocation and ownership are
        # checked again by the normal authenticated route.
        deadline=time.monotonic()+60
        try:
            handler.wfile.write(b'retry: 2000\nevent: account\ndata: {}\n\n');handler.wfile.flush()
            while not stop.is_set() and time.monotonic()<deadline:
                next_version=self.wait(tenant,account,version,min(10,max(0,deadline-time.monotonic())))
                if stop.is_set():break
                raw=b'event: account\ndata: {}\n\n' if next_version!=version else b': keepalive\n\n'
                handler.wfile.write(raw);handler.wfile.flush();version=next_version
        except (BrokenPipeError,ConnectionResetError,OSError):pass
