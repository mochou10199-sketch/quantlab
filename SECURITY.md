# 存储加密与完整性校验

数据库使用 SQLCipher 4（当前库 4.12.0 community）：AES-256-CBC 加密数据页，每页 HMAC-SHA512 认证，在读取时验证。数据库、WAL 和加密备份中的业务记录不以明文保存，SQL 临时数据使用内存。完整性检查使用 `cipher_integrity_check` 和 SQLite 结构检查。独立的 SHA-256 内容哈希用于迁移逐表比对，以及导出/归档恢复核对。

密码使用随机盐的 PBKDF2-HMAC-SHA256，600,000 次迭代。旧的 210,000 次哈希保持可登录，在成功登录后重算升级；没有保存明文密码。会话令牌保持 SHA-256 摘要存储。

## 已保护范围

- `runtime/quant.db` 中的全部业务表：用户、会话、策略、行情、分析、持仓、订单、自动交易记录、估值采样，以及币安永续合约 / 迅投 MiniQMT 实盘网关凭证（`broker_credentials`）、合约账户与跟单绑定记录等。实盘凭证落盘加密且接口仅返回脱敏摘要（如 `su1Qc...8akf`、`***...9aws1`），主网与 A 股实盘委托均强制要求 `CONFIRM` 二次确认。
- `runtime/archive` 中的两份历史数据库，及迁移新生成的恢复备份。
- 历史图片和 CSV 移入 `runtime/archive/protected-files.enc.db`，保存原相对路径和内容哈希，可显式恢复。
- 浏览器研究草稿与评审备注改存租户隔离的 `protected_drafts` 表。对应用户登录/刷新页面后，将该浏览器已有的 QuantLab 明文草稿迁入数据库，并在服务器确认成功后移除原缓存；其他浏览器或尚未登录的用户缓存需分别完成此迁移。
- 页面下载的 JSON / CSV 改为 `.qlenc` 加密包。包中是 SQLCipher 加密数据库的 Base64 编码和密钥编号，不包含密钥。Base64 本身不是加密，加密由内部 SQLCipher 数据库提供。

登录后网页与应用进程仍需解密读取记录。存储加密不等于网页内容、所有进程内字符串或本地 HTTP 都变成密文。源码、静态 UI、方案文档、验证截图及测试报告不属于业务数据库，保持可阅读。之前已下载到其他位置的文件、系统备份和旧磁盘块不由本次迁移保证清除。删除明文文件不代表 SSD 物理安全擦除。

## 密钥与依赖

密钥是随机生成的 32 字节，默认独立存放在 `~/.local/share/quantlab/keys/`（目录权限 0700、文件权限 0600）。密钥编号在数据库旁的 `.security.json` 配置中，密钥不会发送给网页或写入源码/迁移报告。依赖位于忽略版本管理的 `.vendor`。

**备份需同时保留加密数据库、同名 `.security.json` 配置和对应密钥文件，密钥应另行妥善备份。仅复制项目文件夹不能在新机器恢复数据。密钥丢失无法解密；密钥与数据库一起被取得时，存储加密不能阻止读取。**

安装匹配当前 Python 与平台的依赖：

```sh
python3 -m pip install --only-binary=:all: --target .vendor -r requirements-security.txt
```

本机安装的是 Python 3.9 macOS universal2 wheel，使用 `/usr/bin/python3` 启动。换用其他 Python 版本需安装匹配 wheel；依赖或密钥缺失时系统报错并停止，不会回退明文、重建密钥或清空数据。

## 迁移与恢复

离线迁移工具先取得数据库进程锁，检查 WAL，创建加密副本，比较迁移前后每张表的记录数及 SHA-256 哈希，验证 HMAC 和结构完整性，生成加密恢复备份后才替换原文件。原始 `user_version` 被保留，启动后正常应用后续迁移。

以下命令从项目根目录执行。完整校验可对停服后的数据库运行：

```sh
/usr/bin/python3 tools/protect_storage.py --check runtime/quant.db
```

恢复加密备份至新文件（工具不覆盖现有文件）：

```sh
/usr/bin/python3 tools/protect_storage.py --restore-database runtime/quant.db.pre-encryption.enc.db --output runtime/restored.db
/usr/bin/python3 app/server.py --db runtime/restored.db --port 8766
```

显式解密下载包，需要本机仍有对应密钥，输出路径必须尚不存在：

```sh
/usr/bin/python3 tools/protect_storage.py --decrypt-export /absolute/path/paper-account.json.qlenc --output /absolute/path/recovered-account.json
```

显式恢复原归档图片和 CSV 至新目录：

```sh
/usr/bin/python3 tools/protect_storage.py --restore-archive runtime/archive/protected-files.enc.db --output /absolute/path/recovered-archive
```

本机账户查看与交互式密码重置（要求本机具备对应 SQLCipher 密钥权限，密码不在命令行参数中明文传递）：

```sh
/usr/bin/python3 tools/manage_users.py --list
/usr/bin/python3 tools/manage_users.py --reset-password <username>
```

完整性验证可以发现页篡改和错误密钥；它不承诺识别持有密钥的授权写入，也不提供对整个有效旧备份被替换回滚的独立证明。

## 验证

### 用户工作区隔离

每次注册生成独立的工作区标识，数据库以唯一索引禁止两个用户共用工作区。项目、数据集、回测、模拟账户及订单、自动交易配置、分析结果、事件评估、行情订阅、草稿和执行耗时统计按已认证用户隔离；子记录通过所属项目或账户确定归属。越权访问返回无资源，后台不会信任客户端传入的用户归属。

迁移 011 增加数据库触发器，拒绝订单引用其他用户的账户或数据集、回测引用其他用户的数据集、自动交易配置引用其他用户的账户、交收记录引用另一账户订单，以及业务记录的工作区转移。浏览器退出或重新登录时清空业务状态、关闭账户推送、更新会话代次；迟到响应和上一代会话尚未发送的草稿写入不会应用到新会话。请求携带工作区标识；同一浏览器另一标签切换登录 Cookie 后，旧标签请求在执行业务读写前被拒绝。

股票目录、交易所规则和原始公开行情、公开财报使用公共缓存。个人资金、持仓、订单、策略参数、事件评估及分析结果不放入公共缓存。这里采用同一加密数据库中的逻辑隔离；服务器计算资源与公共行情连接共享，未提供每用户独立服务器或独立数据库密钥。拥有本机数据库密钥的系统管理员权限超出应用用户隔离的范围。

回归证据：`tests/test_user_isolation.py`、`verification/user-isolation-browser.json`、`verification/user-isolation-deployment.json`、`verification/USER-ISOLATION-VERIFICATION.md`。

新增测试覆盖数据库/WAL 无明文、普通 SQLite 无法读取、错误及缺失密钥拒绝、页篡改检测、迁移与加密备份哈希一致、旧密码登录升级、草稿租户隔离、加密导出与恢复，以及12线程共1800次连接读写。浏览器在独立账户验证旧缓存迁移、延迟合并保存、加密下载与无 JavaScript 错误。最终测试数量及性能结果见验证报告。

证据：`verification/storage-migration-*.json`、`verification/storage-security-browser.json`。恢复与加密后性能结果补充于 `verification/STORAGE-SECURITY-VERIFICATION.md`。

参考：[SQLCipher API 与完整性检查](https://www.zetetic.net/sqlcipher/sqlcipher-api/)、[SQLCipher Python 绑定](https://pypi.org/project/sqlcipher3/)。
