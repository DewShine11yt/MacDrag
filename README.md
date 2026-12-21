# MacDrag

Three-finger drag for Windows Precision Touchpads.

把指针移到窗口标题栏、文件或文字上，三指轻触触控板并移动，抬手松开。默认不需要按下触控板。开启拖拽锁定后，抬手行为会改变。

## 运行

需要 Windows 10/11、精密触控板和 Python 3.12。下载并解压源码，在项目根目录打开 PowerShell：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\pythonw.exe run.pyw
```

在设置中调整拖动速度、平滑度和起步阈值。若三指移动触发切换应用，请在 Windows 的触控板设置中将三指轻扫、轻触设为“无”。非精密触控板可能无法提供所需触点数据。

关闭设置窗口后程序驻留托盘。追加参数 `--background` 可静默启动。配置和日志位于 %APPDATA%\MacDrag；开启登录自启会写入当前用户的 Run 注册表项，移动源码目录前请先关闭自启。已有安装版与源码版共用配置和单实例，请勿同时运行。

## 测试

使用虚拟环境中的 python.exe 运行 tools/test_engine.py。该测试模拟鼠标操作，不代表已验证真实硬件、桌面特效或重启登录行为。

## License

Copyright (C) 2026 DewShine. MacDrag is licensed under the [GNU GPL version 3 only](LICENSE) (SPDX: GPL-3.0-only), without warranty. PySide6 and Qt are separate dependencies governed by their own licenses.
