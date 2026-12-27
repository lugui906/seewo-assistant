"""把 PyInstaller 的输出目录打成 MSI（按用户安装，不需要管理员权限）。

关键点（踩过的坑都在这）：
1. `schema` / `sequence` 是 msilib 的**子模块**，要从 `msilib.schema.tables`
   和 `msilib.sequence.<表名>` 取，根级 `msilib.schema` 是不存在的。
2. `add_tables(db, sequence)` 传的是 sequence 模块本身，不是列表。
3. 按用户安装靠 `ALLUSERS=2` + `MSIINSTALLPERUSER=1` 两个属性，
   装到 %LocalAppData%\\Programs\\希沃助手，全程不弹 UAC。
4. 快捷方式必须挂在**有 KeyPath 文件的组件**上，否则 MSI 校验不过。

命令行：
  python build_msi.py             只生成 MSI
  python build_msi.py --install   生成后静默安装
  python build_msi.py --uninstall 卸载
"""
import io
import os
import subprocess
import sys
import warnings

warnings.filterwarnings("ignore")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "qt"))
from app_version import VERSION  # 与设置中心显示的版本号同源
DIST = os.path.join(ROOT, "dist")
SRC = os.path.join(DIST, "TS SPARK")
OUT_MSI = os.path.join(DIST, "TS SPARK.msi")
LOG = os.path.join(ROOT, "build-msi.log")

PRODUCT_NAME = "TS SPARK"
MANUFACTURER = "TS SPARK"
# 改名换了产品码（同一台机器上旧产品要能卸掉），UpgradeCode 保持不变。
PRODUCT_CODE = "{9C41F7B2-6E8D-4A25-83F1-7B4E2D95C08A}"
UPGRADE_CODE = "{1D9E4C27-8B53-4A6F-B0E2-5C7A9F3D1846}"
# 改名前的旧产品，安装前先静默卸载，避免两个产品并存
OLD_PRODUCTS = ["{7F3B0A61-4C2D-4B8E-9A15-2E6D5C8B71A3}"]
EXE_NAME = "TS SPARK.exe"

# 核心 / 一键下课（桌面 + 开始菜单，课堂检测入口已隐藏）
SHORTCUTS = [
    ("ScDeskCore", "DesktopFolder", "TS SPARK", None),
    ("ScDeskClassOver", "DesktopFolder", "一键下课", "classover"),
    ("ScMenuCore", "ProgramMenuDir", "TS SPARK", None),
    ("ScMenuClassOver", "ProgramMenuDir", "一键下课", "classover"),
]


def say(msg=""):
    line = str(msg)
    print(line)
    try:
        with io.open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def create_db(path):
    """自己建库，关键是先写 SummaryInformation 的 Codepage=936。

    为什么不能用 msilib.init_database：它用 Record.SetString 写中文，
    绕过了数据库代码页校验；之后 add_data 走 MsiViewModify(INSERT) 时会
    按代码页校验，中文就报 UnicodeDecodeError。所以必须先把代码页设成
    936（简体中文），让整个库都按 GBK 存中文。
    """
    import msilib
    import msilib.schema as schema_mod

    try:
        os.remove(path)
    except Exception:
        pass

    db = msilib.OpenDatabase(path, msilib.MSIDBOPEN_CREATE)
    for t in schema_mod.tables:
        t.create(db)
    msilib.add_data(db, "_Validation", schema_mod._Validation_records)

    si = db.GetSummaryInformation(20)
    si.SetProperty(msilib.PID_CODEPAGE, 936)
    si.SetProperty(msilib.PID_TITLE, "Installation Database")
    si.SetProperty(msilib.PID_SUBJECT, PRODUCT_NAME)
    si.SetProperty(msilib.PID_AUTHOR, MANUFACTURER)
    si.SetProperty(msilib.PID_TEMPLATE, "x64;2052" if msilib.AMD64 else "Intel;2052")
    si.SetProperty(msilib.PID_REVNUMBER, msilib.gen_uuid())
    si.SetProperty(msilib.PID_WORDCOUNT, 2)
    si.SetProperty(msilib.PID_PAGECOUNT, 200)
    si.SetProperty(msilib.PID_APPNAME, "SeewoAssistant Setup")
    si.Persist()

    msilib.add_data(db, "Property", [
        ("ProductName", PRODUCT_NAME),
        ("ProductCode", PRODUCT_CODE),
        ("ProductVersion", VERSION),
        ("Manufacturer", MANUFACTURER),
        ("ProductLanguage", "2052"),
    ])
    db.Commit()
    return db


def build():
    import msilib
    import msilib.sequence as sequence_mod

    if not os.path.isfile(os.path.join(SRC, EXE_NAME)):
        say("找不到 %s，请先运行 build_exe.py" % os.path.join(SRC, EXE_NAME))
        return 1

    db = create_db(OUT_MSI)
    say("数据库已建立（代码页 936，支持中文）")

    # 建表 + 标准动作序列
    try:
        msilib.add_tables(db, sequence_mod)
        say("表与动作序列已建立")
    except Exception as e:
        say("add_tables 失败（%s），改为手动写序列" % e)
        for name in sequence_mod.tables:
            try:
                msilib.add_data(db, name, getattr(sequence_mod, name))
            except Exception as e2:
                say("  序列 %s 写入失败: %s" % (name, e2))

    # ---- 属性 ----
    props = [
        ("UpgradeCode", UPGRADE_CODE),
        ("ALLUSERS", "2"),
        ("MSIINSTALLPERUSER", "1"),
        ("ARPNOMODIFY", "1"),
        ("ARPNOREPAIR", "1"),
    ]
    ico = os.path.join(ROOT, "qt", "app.ico")
    if os.path.isfile(ico):
        props.append(("ARPPRODUCTICON", "InstallIcon"))
    msilib.add_data(db, "Property", props)
    if os.path.isfile(ico):
        msilib.add_data(db, "Icon", [("InstallIcon", msilib.Binary(ico))])

    msilib.add_data(db, "Feature", [
        ("Main", None, "TS SPARK", "全部功能", 1, 1, "TARGETDIR", 0),
    ])
    # FeatureComponents 由 start_component() 自动写入，这里不能手写（会重复键）

    cab = msilib.CAB("distfiles")
    root = msilib.Directory(db, cab, None, SRC, "TARGETDIR", "SourceDir")
    lad = msilib.Directory(db, cab, root, "", "LocalAppDataFolder", ".")
    # DefaultDir 不能带路径分隔符（否则 MSI 报 2714），所以拆成两级
    progs = msilib.Directory(db, cab, lad, "", "ProgramsFolder", "Programs")
    inst = msilib.Directory(db, cab, progs, "", "INSTALLDIR", "TS SPARK")

    # 把两个系统文件夹变成可用的 Directory 键：当 Directory 表里存在与属性同名的
    # 条目时，MSI 用属性值作为它的实际路径。这样快捷方式才能放进子文件夹。
    # 开始菜单再建一个「希沃助手」子文件夹，不散落在 Programs 根目录。
    msilib.add_data(db, "Directory", [
        ("DesktopFolder", "TARGETDIR", "."),
        ("ProgramMenuFolder", "TARGETDIR", "."),
        ("ProgramMenuDir", "ProgramMenuFolder", "TS SPARK"),
    ])

    # Feature 表已经用 add_data 写过一行，这里不能再调 msilib.Feature()
    # （它会再插一遍同样主键 → 重复键错误，而 _msi 报告错误要回读中文，
    #  又会触发编码异常，掩盖真正原因）。start_component 只需要一个带 id 的对象。
    class _Feat:
        id = "Main"

    # add_file() 内部用的是模块级 current_feature（原本由 Feature.set_current() 设）。
    # 我们没走 Feature 类，所以这里手动给上。
    msilib.current_feature = _Feat()

    inst.start_component(component="CompMain", feature=_Feat(), flags=0, keyfile=EXE_NAME)

    total = [0]
    todo = [(inst, SRC)]
    while todo:
        d, real = todo.pop()
        for name in sorted(os.listdir(real)):
            full = os.path.join(real, name)
            if os.path.isdir(full):
                logical = "D_" + msilib.make_id(name)
                sub = msilib.Directory(db, cab, d, name, logical, name)
                todo.append((sub, full))
            else:
                d.add_file(name)
                total[0] += 1
    say("收集文件 %d 个" % total[0])

    # ---- 快捷方式 ----
    rows = []
    for sid, folder, label, args in SHORTCUTS:
        rows.append((sid, folder, label, "CompMain",
                     "[INSTALLDIR]" + EXE_NAME, args,
                     None, None, None, None, None, "INSTALLDIR"))
    msilib.add_data(db, "Shortcut", rows)
    say("快捷方式 %d 个（桌面 + 开始菜单，核心 / 一键下课）" % len(rows))

    # 开机自启（HKCU Run）。Registry 表 Root 列：-1 = HKEY_CURRENT_USER，
    # 0 = HKLM（这台机器没提权，写 HKLM 会报 1406），2 = HKEY_USERS。
    run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
    msilib.add_data(db, "Registry", [
        ("RegAI", -1, run_key, "SeewoAssistantAI",
         '"[INSTALLDIR]%s" ball' % EXE_NAME, "CompMain"),
        ("RegUsb", -1, run_key, "SeewoUsbGuard",
         '"[INSTALLDIR]%s" usb' % EXE_NAME, "CompMain"),
    ])
    say("开机自启项 2 个（AI 助手托盘、U 盘管理托盘）")

    cab.commit(db)
    db.Commit()

    size = os.path.getsize(OUT_MSI) if os.path.isfile(OUT_MSI) else 0
    say("MSI: %s" % OUT_MSI)
    say("体积: %.0f MB" % (size / 1024.0 / 1024.0))
    return 0 if size > 0 else 1


def msiexec(args, timeout=900):
    return subprocess.run(["msiexec"] + args, capture_output=True, timeout=timeout).returncode


def _rm_old_install():
    """改名收尾：旧产品卸掉后，把残留的旧目录/旧快捷方式也清掉。"""
    import shutil
    old_dir = os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Programs\希沃助手")
    old_exe = os.path.join(old_dir, "希沃助手.exe")
    if os.path.isfile(old_exe):
        say("清理旧程序目录: %s" % old_dir)
        shutil.rmtree(old_dir, ignore_errors=True)
    desktop = os.path.join(os.environ.get("USERPROFILE", ""), "Desktop")
    paths = [
        os.path.join(desktop, "希沃助手.lnk"),
        os.path.join(desktop, "希沃助手 - 快捷方式.lnk"),
        os.path.join(os.environ.get("APPDATA", ""),
                     r"Microsoft\Windows\Start Menu\Programs\希沃助手"),
    ]
    for p in paths:
        try:
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True)
                say("清理旧开始菜单: %s" % p)
            elif os.path.isfile(p):
                os.remove(p)
                say("清理旧快捷方式: %s" % p)
        except Exception:
            pass


def _rm_current_install():
    """卸载后清掉可能残留的程序目录（只清程序文件，不碰 Documents 数据）。"""
    import shutil
    cur = os.path.join(os.environ.get("LOCALAPPDATA", ""),
                       r"Programs\TS SPARK")
    if os.path.isdir(cur):
        try:
            shutil.rmtree(cur, ignore_errors=True)
            say("清理残留程序目录: %s" % cur)
        except Exception:
            pass


def install():
    say()
    # 覆盖安装：不管同版本还是旧版本，先把当前产品卸掉再装。
    # 用户数据在 Documents\TS SPARK，不会被删。
    subprocess.run(["taskkill", "/f", "/im", EXE_NAME], capture_output=True)
    subprocess.run(["taskkill", "/f", "/im", "希沃助手.exe"],
                   capture_output=True)
    for old in OLD_PRODUCTS:
        say("--- 卸载旧产品 %s ---" % old)
        rc = msiexec(["/x", old, "/qn", "/norestart",
                      "/l*v", os.path.join(ROOT, "msi-uninstall.log")])
        say("旧产品卸载返回码: %s（0 成功 / 1605 本来没装）" % rc)
    say("--- 卸载当前产品 %s（覆盖安装）---" % PRODUCT_CODE)
    rc_x = msiexec(["/x", PRODUCT_CODE, "/qn", "/norestart",
                    "/l*v", os.path.join(ROOT, "msi-uninstall.log")])
    say("当前产品卸载返回码: %s（0 成功 / 1605 本来没装）" % rc_x)
    _rm_old_install()
    _rm_current_install()
    say()
    say("--- 静默安装（按用户，不弹 UAC）---")
    rc = msiexec(["/i", OUT_MSI, "/qn", "/norestart",
                  "/l*v", os.path.join(ROOT, "msi-install.log")])
    # 兜底：万一仍有 1638（同 ProductCode 已装），再卸一次重装。
    if rc == 1638:
        say("返回码 1638，再次卸载后重装")
        subprocess.run(["taskkill", "/f", "/im", EXE_NAME], capture_output=True)
        msiexec(["/x", PRODUCT_CODE, "/qn", "/norestart",
                 "/l*v", os.path.join(ROOT, "msi-uninstall.log")])
        _rm_current_install()
        rc = msiexec(["/i", OUT_MSI, "/qn", "/norestart",
                      "/l*v", os.path.join(ROOT, "msi-install.log")])
    say("安装返回码: %s（0 成功 / 3010 需重启）" % rc)
    target = os.path.join(os.environ.get("LOCALAPPDATA", ""),
                          r"Programs\TS SPARK", EXE_NAME)
    ok = os.path.isfile(target)
    say("安装位置存在: %s (%s)" % (target, ok))
    if rc in (0, 3010) and not ok:
        say("警告：安装返回成功但目标 exe 不存在")
        rc = 9
    return rc


def uninstall():
    say()
    say("--- 静默卸载 ---")
    rc = msiexec(["/x", PRODUCT_CODE, "/qn", "/norestart",
                  "/l*v", os.path.join(ROOT, "msi-uninstall.log")])
    say("卸载返回码: %s" % rc)
    return rc


def main():
    try:
        os.remove(LOG)
    except Exception:
        pass
    if "--uninstall" in sys.argv:
        return uninstall()
    rc = build()
    if rc == 0 and "--install" in sys.argv:
        rc = install()
    return rc


if __name__ == "__main__":
    sys.exit(main())
