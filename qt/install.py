"""安装/卸载：只给「核心」和「一键下课」建快捷方式，其余功能从启动器/托盘进。

用法：
  python install.py              安装（含 AI 托盘开机自启）
  python install.py --uninstall   卸载

为什么只留两个快捷方式：
把 6 个功能全铺在桌面上，老师和孩子都找不到重点，桌面也很乱。
核心入口 + 最常用的「一键下课」就够了，其余从启动器点。
"""
import base64
import os
import subprocess
import sys


def _res_dir():
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


HERE = _res_dir()

# 只建这两个快捷方式：名称, 模式, 说明
SHORTCUTS = [
    ("TS SPARK", "", "TS SPARK（所有功能从这里进）"),
    ("一键下课", "classover", "定格桌面并拍照"),
]

# 其它模式的旧快捷方式，安装/卸载时顺手清掉，避免桌面上留一堆
OLD_NAMES = [
    "希沃助手", "分贝检测仪", "分贝检测", "课堂监测", "课堂检测", "AI小助手", "AI小悬浮球", "AI 助手",
    "班级记录仪", "上报班主任", "一键上报班主任", "行政积分", "U盘管理",
]

PYW_CANDIDATES = [
    os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Programs\Aaim\python\pythonw.exe"),
]


def pythonw():
    for p in PYW_CANDIDATES:
        if os.path.isfile(p):
            return p
    import shutil
    return shutil.which("pythonw.exe")


def app_target():
    """返回 (可执行文件, 是否需要把 app.py 作为第一个参数)。

    源码运行：pythonw.exe + app.py
    打包运行：TS SPARK.exe（模式直接作为参数）
    """
    if getattr(sys, "frozen", False):
        return sys.executable, False
    exe = pythonw()
    if not exe:
        return None, False
    return exe, True


def run_ps(script):
    script = "[Console]::OutputEncoding=[Text.Encoding]::UTF8\n" + script
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                          "-EncodedCommand", encoded], capture_output=True)
    sys.stdout.write(out.stdout.decode("utf-8", "replace"))
    err = out.stderr.decode("utf-8", "replace").strip()
    if err and "CLIXML" not in err:
        sys.stderr.write(err + "\n")
    return out.returncode


def build_script(uninstall, exe, need_app_arg, no_startup):
    app_py = os.path.join(HERE, "app.py")
    ico = os.path.join(HERE, "app.ico")

    def args_for(mode):
        parts = []
        if need_app_arg:
            parts.append('"%s"' % app_py)
        if mode:
            parts.append(mode)
        return " ".join(parts)

    lines = [
        '$desktop = [Environment]::GetFolderPath("Desktop")',
        '$startMenu = Join-Path ([Environment]::GetFolderPath("Programs")) "TS SPARK"',
        '$shell = New-Object -ComObject WScript.Shell',
        '$made = 0; $removed = 0',
        'function New-Lnk([string]$path, [string]$argLine, [string]$desc) {',
        '  $lnk = $shell.CreateShortcut($path)',
        '  $lnk.TargetPath = "%s"' % exe,
        '  $lnk.Arguments = $argLine',
        '  $lnk.WorkingDirectory = "%s"' % HERE,
        '  $lnk.IconLocation = "%s,0"' % ico,
        '  $lnk.Description = $desc',
        '  $lnk.WindowStyle = 1',
        '  $lnk.Save()',
        '}',
    ]

    names = [n for n, _, _ in SHORTCUTS] + OLD_NAMES
    if uninstall:
        for name in names:
            for d in ("$desktop", "$startMenu"):
                lines.append('$p = Join-Path %s "%s.lnk"; if (Test-Path $p) '
                             '{ Remove-Item $p -Force; $removed++ }' % (d, name))
        lines.append('Remove-ItemProperty -Path '
                     '"HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run" '
                     '-Name "SeewoAssistantAI" -ErrorAction SilentlyContinue')
        lines.append('Remove-ItemProperty -Path '
                     '"HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run" '
                     '-Name "SeewoUsbGuard" -ErrorAction SilentlyContinue')
        lines.append('if (Test-Path $startMenu) { $left = Get-ChildItem $startMenu -Force;'
                     ' if (-not $left) { Remove-Item $startMenu -Force } }')
        lines.append('Write-Output ("已移除快捷方式 " + $removed + " 个，自启已取消。")')
        return "\n".join(lines)

    # 先清掉旧快捷方式
    for name in OLD_NAMES:
        for d in ("$desktop", "$startMenu"):
            lines.append('$p = Join-Path %s "%s.lnk"; if (Test-Path $p) '
                         '{ Remove-Item $p -Force }' % (d, name))
    lines.append('if (-not (Test-Path $startMenu)) '
                 '{ New-Item -ItemType Directory -Path $startMenu | Out-Null }')
    for name, mode, desc in SHORTCUTS:
        for d in ("$desktop", "$startMenu"):
            lines.append('New-Lnk (Join-Path %s "%s.lnk") \'%s\' "%s"; $made++'
                         % (d, name, args_for(mode), desc))

    if not no_startup:
        # AI 助手：托盘常驻 + 开机自启
        lines.append('$cmd = \'"%s" %s\'' % (exe, args_for("ball")))
        lines.append('Set-ItemProperty -Path '
                     '"HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run" '
                     '-Name "SeewoAssistantAI" -Value $cmd')
        # U 盘管理：托盘常驻 + 开机自启
        lines.append('$cmd2 = \'"%s" %s\'' % (exe, args_for("usb")))
        lines.append('Set-ItemProperty -Path '
                     '"HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run" '
                     '-Name "SeewoUsbGuard" -Value $cmd2')

    lines.append('Write-Output ("已创建快捷方式 " + $made + " 个（桌面 + 开始菜单，只有核心和一键下课）")')
    if not no_startup:
        lines.append('Write-Output "AI 助手 / U 盘管理 已登记开机自启（托盘常驻）"')
    return "\n".join(lines)


def main():
    uninstall = "--uninstall" in sys.argv
    no_startup = "--nostartup" in sys.argv

    exe, need_app_arg = app_target()
    if uninstall:
        return run_ps(build_script(True, "", False, no_startup))
    if not exe:
        print("找不到 pythonw.exe / 打包后的 exe")
        return 1
    if need_app_arg and not os.path.isfile(os.path.join(HERE, "app.py")):
        print("找不到 app.py")
        return 1
    return run_ps(build_script(False, exe, need_app_arg, no_startup))


if __name__ == "__main__":
    sys.exit(main())
