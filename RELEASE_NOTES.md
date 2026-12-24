## Lightpanda Windows x64 便携版（本仓库自动构建）

由 GitHub Actions 在打 `portable-v*` 标签时自动从源码构建并发布。

### 包内文件
| 文件 | 说明 |
|---|---|
| `lightpanda.exe` | Windows x64 原生可执行文件 |
| `cacert.pem` | CA 根证书（HTTPS 访问需要，与 exe 同目录） |
| `FIX_dynamic_import_crash.md` | 动态/静态 `import()` 崩溃根因与修复说明 |
| `VCRUNTIME140*.dll` | VC 运行库 |
| `README-WINDOWS.txt` / `LICENSE` | 使用说明与 AGPL-3.0 协议 |

### 用法
```
.\lightpanda.exe fetch --ca-cert cacert.pem --dump html https://www.natfrp.com/
```
需显式用 `--ca-cert` 指定包内 `cacert.pem`；否则会报 `CertificateHasInvalidBitString`。
