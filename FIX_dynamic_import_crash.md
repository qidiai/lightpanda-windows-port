# Lightpanda Windows 移植版 动态 `import()` 崩溃：根因定位与修复

日期：2026-12-24
目标：`qidiai/lightpanda-windows-port` @ `458b33d`，V8 15.5.35.13，Windows x64
工作目录：`G:\workbuddy-lightpanda`

## 结论（一句话）

崩溃**不是** Windows 混合 CRT / TLS / ABI 边界问题，而是 **Win64 `sret` 隐藏返回缓冲导致回调参数整体右移一位**：
V8 的 `HostImportModuleDynamicallyCallback` 返回 `MaybeLocal<Promise>`（8 字节但非 trivial，clang-cl 通过 RCX 传隐藏返回缓冲），
而 Zig 侧回调按普通 C ABI 声明（`?*v8.Promise` 经 RAX 返回），于是第一个参数拿到的是返回缓冲地址而不是 `Local<Context>`，
`fromC()` → `GetAlignedPointerFromEmbedderData()` 触发 `IsNativeContext` DCHECK 失败（Release 版 DCHECK 关闭后读野指针 → 段错误 / EXIT=139）。

## 完整崩溃栈（Debug 包实测）

```
# Fatal error in ..\..\..\src\api\api-inl.h, line 147
# Debug check failed: i::ValueHelper::IsEmpty(that) ||
#   IsNativeContext(i::Tagged<i::Object>(i::ValueHelper::ValueAsAddress(that))).

v8::EmbedderDataFor                       [api.cc:964]
v8::Context::GetAlignedPointerFromEmbedderData [api.cc:1045]
v8__Context__GetAlignedPointerFromEmbedderData [binding.cpp:868]
fromC                                     [Context.zig:153]
dynamicModuleCallback                     [Context.zig:604]
v8::internal::Isolate::RunHostImportModuleDynamicallyCallback [isolate.cc:7372]
v8::internal::Runtime_DynamicImportCall  [runtime-module.cc:12]
...
v8__Module__Evaluate                     [binding.cpp:1067]
```

## 打点证据

在 `Context.zig` 动态回调入口插入 `[LPDBG]` 打印 5 个实参及其"slot 内容"：

```
c_context = 0xcfafffb190   (栈地址，sret 缓冲)
opts      = 0x2851143f020
resource  = 0x...028
spec      = 0x...030
attrs     = ...
c_context slot content = 0x284a8dbf438   (偶数，非 tagged HeapObject)
opts      slot content = 0x6f011d130d    (奇数 = tagged HeapObject，即 NativeContext)
```

`opts` 才是真正的 `Local<Context>`，证明参数右移一位。

关键源码依据：
- `include/v8-callbacks.h:384`：`using HostImportModuleDynamicallyCallback = MaybeLocal<Promise> (*)(Local<Context>, Local<Data>, Local<Value>, Local<String>, Local<FixedArray>);`
- `src/execution/isolate.cc:7298`：`api_context = v8::Utils::ToLocal(native_context());`
- `src/api/api-inl.h:147`：`MAKE_OPEN_HANDLE(Context, NativeContext)` 的 `IsNativeContext` DCHECK
- `include/v8-internal.h:1850`：`ValueAsAddress()` 解引用 slot 内容

## 修复（改 `zig-pkg/v8-.../src/binding.cpp`，即 staged 到 V8 树的 `binding.cpp`）

### 1. 动态 import 回调 shim

```cpp
typedef void* (*ZigHostImportModuleDynamicallyCallback)(
        const v8::Context*, const v8::Data*, const v8::Value*,
        const v8::String*, const v8::FixedArray*);

static ZigHostImportModuleDynamicallyCallback zig_dynamic_import_callback = nullptr;

static v8::MaybeLocal<v8::Promise> win_port_dynamic_import_shim(
        v8::Local<v8::Context> context,
        v8::Local<v8::Data> host_defined_options,
        v8::Local<v8::Value> resource_name,
        v8::Local<v8::String> specifier,
        v8::Local<v8::FixedArray> import_attributes) {
    void* result = zig_dynamic_import_callback(
        local_to_ptr(context), local_to_ptr(host_defined_options),
        local_to_ptr(resource_name), local_to_ptr(specifier),
        local_to_ptr(import_attributes));
    return ptr_to_maybe_local(static_cast<const v8::Promise*>(result));
}

void v8__Isolate__SetHostImportModuleDynamicallyCallback(
        v8::Isolate* isolate,
        v8::HostImportModuleDynamicallyCallback callback) {
    zig_dynamic_import_callback =
        reinterpret_cast<ZigHostImportModuleDynamicallyCallback>(callback);
    isolate->SetHostImportModuleDynamicallyCallback(win_port_dynamic_import_shim);
}
```

### 2. 静态 import 的 resolve 回调同源修复

`v8__Module__InstantiateModule` 直接把 Zig 回调传给返回 `MaybeLocal<Module>` 的
`v8::Module::ResolveModuleCallback`，同样错位（已用 `static_js.html` 复现同一 DCHECK）：

```cpp
typedef void* (*ZigResolveModuleCallback)(
        const v8::Context*, const v8::String*, const v8::FixedArray*,
        const v8::Module*);
static ZigResolveModuleCallback zig_resolve_module_callback = nullptr;

static v8::MaybeLocal<v8::Module> win_port_resolve_module_shim(...) {
    void* result = zig_resolve_module_callback(
        local_to_ptr(context), local_to_ptr(specifier),
        local_to_ptr(import_attributes), local_to_ptr(referrer));
    return ptr_to_maybe_local(static_cast<const v8::Module*>(result));
}

void v8__Module__InstantiateModule(..., ResolveModuleCallback cb, v8::Maybe<bool>* out) {
    auto prev = zig_resolve_module_callback;
    zig_resolve_module_callback = reinterpret_cast<ZigResolveModuleCallback>(cb);
    *out = ptr_to_local(&self)->InstantiateModule(ptr_to_local(&ctx),
                                                  win_port_resolve_module_shim);
    zig_resolve_module_callback = prev;   // 支持嵌套调用
}
```

思路：V8 用正确的 C++ ABI 调用 shim，shim 再把 `Local<T>` 用项目已有的
`local_to_ptr` / `ptr_to_maybe_local` 转成 Zig 的裸指针 C ABI。不改动任何 Zig 业务逻辑。

## 为产出 Debug 包所做的构建侧改动（仅本机，建议整理为独立 PR）

维护者只验证了 Release CRT 路径，Debug 构建会额外拉入 `msvcrtd.lib` / `ucrtbased.dll`，需要补齐：

| 文件 | 改动 |
| --- | --- |
| `win-port/filtered-libs/msvcrtd.lib` | 新增。用 `make_filtered_msvcrtd.py` 解析 COFF archive，剔除 `guard_support.obj`（`__guard_check_icall_fptr` / `__guard_dispatch_icall_fptr` 与 `libmingw32.lib` 重复），用 `lib.exe` 重建 1333 个成员。 |
| `win-port/filtered-libs/ucrtd.lib` | 新增。用 `make_filtered_ucrtd.py` 做符号手术：剔除 `strtold`/`wcstold` 两个 short import object，并**重建两级 linker member 符号索引**（含偏移重算与奇偶 pad 修正）。 |
| `build.zig` | Windows 分支新增 `-lucrtd`、`-lsynchronization`（提供 `_CrtSetReportMode`/`_free_dbg` 与 `WaitOnAddress`/`WakeByAddress*`）。 |
| `win-port/shims.c` | 新增 `__guard_dispatch_icall_dummy` 及 4 个 XFG/CastGuard 惰性指针桩（CFG 在本移植版已禁用）。 |
| `zig-pkg/v8-.../build.zig` | `v8_tree_compat` 改用 CIPD `python3.exe` 绝对路径（避开 WindowsApps stub 的 9009/49）；`gn.exe`/`ninja.exe` 改用 V8 树内 CIPD 路径；`clang_update` 改 `--print-revision`。 |
| `build_debug.ps1` | PATH 前置 CIPD python bin；Unicode 日志用 `Tee-Object`。 |

## 验证结果

| 用例 | 修复前 | 修复后 |
| --- | --- | --- |
| `dyn_js.html`（`import('/mod.js')`） | `Fatal error api-inl.h:147`，EXIT=3 / 139 | `DYNAMIC_IMPORT_OK`，EXIT=0 |
| `static_js.html`（`import {v} from '/mod.js'`） | 同一 DCHECK，EXIT=-2147483645 | `STATIC_IMPORT_OK`，EXIT=0 |
| `https://www.natfrp.com/` | 稳定段错误（EXIT=139） | 首页 + 6 个脚本执行完成，`navigation done`，EXIT=0 |

产物：`G:\workbuddy-lightpanda\lightpanda-windows-port\zig-out\bin\lightpanda.exe`（180 MB）
与 `lightpanda.pdb`（551 MB），`-Doptimize=Debug -Dcpu=x86_64`，V8 `is_debug=true; symbol_level=1`。

## 对维护者的建议

1. 合入上述两个 shim（可直接作为 PR；属于上游 `lightpandaio/zig-v8-fork` 的 `src/binding.cpp` 范畴）。
2. 若希望官方支持 Debug 构建，补上 filtered `msvcrtd.lib`/`ucrtd.lib` 与 `build.zig` 的两个系统库。
3. 之前 `ISSUE_root_cause_analysis.md` 中"首要嫌疑是 Windows 混合 CRT/TLS/ABI 边界"的判断应由本报告取代：
   ABI 确实是根因，但精确位置是 `MaybeLocal<T>` 返回的 sret 约定，而不是 CRT/TLS 符号冲突。

## 复现与调试资产

- `repro/dyn_js.html`、`repro/static_js.html`、`repro/mod.js`、`repro/serve_repro.py`
- `repro/run_repro.ps1`（Procdump `-ma -e -x` 抓 dump；`-NoDump` 快速模式）
- `repro/analyze_dump.py`（minidump 解析；V8_Fatal 走 `__debugbreak`，Procdump 抓不到 dump，故以符号化栈为准）
- `instrument.py`（`[LPDBG]` 打点二分）
- `make_filtered_msvcrtd.py`、`make_filtered_ucrtd.py`、`inspect_ucrtd.py`
