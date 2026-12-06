#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""可重复执行的脱敏打包管线。

流程：只清空 `_release/staging/` → 按白名单复制暂存区 → 逐条脱敏改写（每条旧串
必须存在，否则报错停止）→ 生成 `requirements.txt` 与 `声明与许可边界.md` →
禁用词扫描 → 功能自检 → 打 zip。`_release/` 下的其他文件不属于清理范围。

原则：
  · 原仓库文件只读，任何改写只发生在 `_release/staging/` 里；
  · 每条改写都断言旧串存在，源文件漂移时立刻失败，不静默漏改；
  · 禁用词扫描与功能自检在脚本内执行，不通过就不生成 zip。

用法：
    python tools/pack_release.py            # 全流程
    python tools/pack_release.py --no-zip   # 只做暂存与校验
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "_release"
STAGE = RELEASE / "staging" / "短剧成片体系"
VERSION = "v1.1.0"
DATE = "2026-11-27"
ZIP_PATH = RELEASE / f"短剧成片体系-{VERSION}-{DATE}.zip"
TOP_DIR = "短剧成片体系"

# ---------------------------------------------------------------- 打包范围
ROOT_FILES = [
    "README.md",
    "AGENTS.md", "SKILL.md", "skill-manifest.json", "从这里开始.md",
    "命令速查.md", "能力登记.md", "导演视觉圣经.md",
    "技术资产_通用.md", "技术资产_H3.md", "技术资产_ComfyUI.md",
    ".gitattributes",
]
INCLUDE_DIRS = [
    "01-创意与剧本", "02-分镜与镜头", "03-角色与视觉资产", "04-视频生成",
    "05-音频", "06-后期与发布", "07-端到端管线", "模板", "tools", "迭代",
]
EXCLUDE_DIR_NAMES = {
    ".git", "_归档", "__pycache__", "00-视频项目", "docs", "对标参考库",
    "archive", "档案馆", "_release", "AISHELL-3_研究样本",
}
EXCLUDE_REL_DIRS = {
    "05-音频/参考音色库/AISHELL-3_研究样本",
}
EXCLUDE_FILES = {
    "tools/pack_release.py",
    "tools/check_source_archive.py",
    # 本地草稿，含本机路径，不进入公开包
    "01-创意与剧本/本地模型剧本生成模板.md",
    "tools/dual_model_drama.py",
    "tools/hybrid_cleaner.py",
    "tools/双模型接力编剧流水线.md",
    "tools/第3棒审校清理_规则加模型三层架构.md",
}
EXCLUDE_SUFFIXES = {
    ".wav", ".mp3", ".flac", ".png", ".jpg", ".jpeg", ".webp",
    ".mp4", ".mov", ".pyc", ".zip",
}
EXCLUDE_PATTERNS = [r"^\.env$", r"^cookies.*\.txt$", r"^.*state.*\.json$"]
TEXT_SUFFIXES = {
    ".md", ".py", ".json", ".yaml", ".yml", ".txt", ".ps1", ".gitattributes",
    ".csv", ".toml", ".ini",
}

# ---------------------------------------------------------------- 改写清单
# 每条 (相对路径, 旧串, 新串)。旧串必须存在，否则整包失败。
# 2026-11-21 体系去耦后，正文与工具已自带脱敏，这里只保留仍需要改的少量条目。
SPEC = [
    # —— 演示案例中的专名：改成角色标签，避免指向任何真实作品 ——
    ("07-端到端管线/片型全流程.md",
     "贪吃灵动的少女误闯王府偷吃点心，意外撞上冷面王爷",
     "贪吃灵动的少女误闯府邸偷吃点心，意外撞上冷面公子"),
    ("07-端到端管线/片型全流程.md",
     "- 主角：苏小棠——古灵精怪", "- 主角：女主——古灵精怪"),
    ("07-端到端管线/片型全流程.md",
     "上元节翻墙误入王府禁地，撞上王爷萧寒，被暗卫误认为刺客",
     "上元节翻墙误入府邸禁地，撞上男主，被护卫误认为刺客"),
    ("07-端到端管线/片型全流程.md",
     "而是被王爷强势留下", "而是被男主强势留下"),
    ("07-端到端管线/片型全流程.md",
     "| 2 | 近景 / 特写 | 固定，极轻缓推 | 苏小棠趴在墙头",
     "| 2 | 近景 / 特写 | 固定，极轻缓推 | 女主趴在墙头"),
    ("07-端到端管线/片型全流程.md",
     "苏小棠往前走，头狠狠撞上了王爷的胸膛。",
     "女主往前走，头狠狠撞上了男主的胸膛。"),

    # —— 参考来源措辞：不指向任何外部数据工程 ——
    ("02-分镜与镜头/分镜工作流.md",
     "先看seek参考", "先看已登记的参考来源"),
    ("03-角色与视觉资产/角色一致性.md",
     "先按项目需要从seek等已登记参考来源确定美术方向，再选定本项目原创角色的身份基准。"
     "seek里的不同人物不能直接拼成同一角色的身份包。",
     "先按项目需要从已登记的参考来源确定美术方向，再选定本项目原创角色的身份基准。"
     "不同参考里的人物不能直接拼成同一角色的身份包。"),
]

# 全局替换：旧串 → 新串；min_total 为全暂存区最少命中总数（防源文件漂移）
TOKENS = [
    ("AI_SHORTDRAMA_HOME", "", 0),
]

# 禁用词（大小写不敏感）；命中必须为 0
FORBIDDEN = [
    "千里江山", "第一次呼吸", "离谱日常", "万象", "协议三", "汴河浮生",
    "王爷的专属试菜员", "备份母亲", "合龙", "子鼠", "守护神", "梦华录",
    "清平乐", "繁花", "LibTV", "九儿", "BigBanana", "Toonflow", "waoowaoo",
    "LocalMiniDrama", "ArcReel", "魔因漫创", "智剧通", "Curious Refuge",
    "Tyler Smith", "Dave Clark", "seek库", "短剧导演台", "TokenGo", "wxb",
    "E:\\", "E:/AI", "C:\\Users", "D:\\Qwenclaw", "BV1", "敦煌飞天",
    "对标参考库",
]
# 作为题材词合法保留的禁用词（逐条人工判断后登记）
ALLOWED_CONTEXT = {
    "山海经": {"02-分镜与镜头/分镜工作流.md", "03-角色与视觉资产/题材取材与角色卡.md"},
}


def log(msg):
    print(msg, flush=True)


def fail(msg):
    print("FAIL: " + msg, flush=True)
    raise SystemExit(1)


def is_excluded_file(rel):
    name = Path(rel).name
    for pat in EXCLUDE_PATTERNS:
        if re.match(pat, name):
            return True
    return False


def collect_sources():
    """按白名单产出 (源路径, 相对路径)。"""
    out = []
    for f in ROOT_FILES:
        p = ROOT / f
        if not p.is_file():
            fail("白名单文件缺失：" + f)
        out.append((p, f))
    for d in INCLUDE_DIRS:
        base = ROOT / d
        if not base.is_dir():
            fail("白名单目录缺失：" + d)
        for dirpath, dirnames, filenames in os.walk(base):
            cur = Path(dirpath)
            rel_dir = cur.relative_to(ROOT).as_posix()
            dirnames[:] = sorted(
                x for x in dirnames
                if x not in EXCLUDE_DIR_NAMES
                and f"{rel_dir}/{x}" not in EXCLUDE_REL_DIRS
            )
            for fn in sorted(filenames):
                p = cur / fn
                rel = p.relative_to(ROOT).as_posix()
                if rel in EXCLUDE_FILES or is_excluded_file(rel):
                    continue
                if p.suffix.lower() in EXCLUDE_SUFFIXES:
                    continue
                out.append((p, rel))
    return out


def stage_files(sources):
    if STAGE.exists():
        shutil.rmtree(STAGE)
    STAGE.mkdir(parents=True)
    for src, rel in sources:
        dst = STAGE / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def read_text(path):
    return path.read_text(encoding="utf-8")


def write_text(path, text):
    path.write_text(text, encoding="utf-8", newline="\n")


def apply_spec():
    """逐条改写；旧串不存在即报错（防源文件漂移后静默漏改）。"""
    cache = {}
    applied = {}
    for rel, old, new in SPEC:
        p = STAGE / rel
        if not p.exists():
            fail(f"改写目标不在暂存区：{rel}")
        if rel not in cache:
            cache[rel] = read_text(p)
        text = cache[rel]
        if old not in text:
            fail(f"旧串不存在（源文件可能已漂移）：{rel} :: {old[:60]!r}")
        text = text.replace(old, new)
        cache[rel] = text
        applied[rel] = applied.get(rel, 0) + 1
    for rel, text in cache.items():
        write_text(STAGE / rel, text)
    return applied


def apply_tokens():
    """全局 token 替换，只处理文本文件。"""
    applied = {}
    totals = {old: 0 for old, _n, _m in TOKENS}
    for p in sorted(STAGE.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in TEXT_SUFFIXES:
            continue
        rel = p.relative_to(STAGE).as_posix()
        text = read_text(p)
        orig = text
        for old, new, _min in TOKENS:
            n = text.count(old)
            if n:
                text = text.replace(old, new)
                totals[old] += n
                applied[rel] = applied.get(rel, 0) + n
        if text != orig:
            write_text(p, text)
    for old, _new, min_total in TOKENS:
        if totals[old] < min_total:
            fail(f"全局 token 命中不足：{old!r} 期望≥{min_total}，实际 {totals[old]}")
    return applied, totals


def fix_manifest():
    """skill-manifest.json：去掉指向不随包内容的路由，并校验 JSON 合法。"""
    p = STAGE / "skill-manifest.json"
    data = json.loads(read_text(p))
    loading = data.get("loading", {})
    old = loading.get("on_demand_only", "")
    want = "研究档、适配资料、历史项目与归档不默认加载，由路由按需引入；默认加载集只含轻量入口"
    if old != want and "对标参考库" not in old and "外部参考库" not in old:
        fail("skill-manifest.json on_demand_only 未按预期包含研究档说明")
    loading["on_demand_only"] = want
    data["loading"] = loading
    write_text(p, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    # 独立复验：JSON 合法 + 关键字段仍在
    reloaded = json.loads(read_text(p))
    for key in ("schema_version", "name", "entry", "protocol", "gates"):
        if key not in reloaded:
            fail("skill-manifest.json 改写后缺字段：" + key)
    subprocess.run([sys.executable, "-m", "json.tool", str(p)],
                   check=True, stdout=subprocess.DEVNULL)


def write_extras():
    """生成 requirements.txt 与 声明与许可边界.md。"""
    req = """# 仅供 tools/ 下的检查闸使用；体系文档本身不依赖任何第三方库。
# 安装：pip install -r requirements.txt
PyYAML>=6.0
numpy>=1.24
"""
    write_text(STAGE / "requirements.txt", req)

    notice = """# 声明与许可边界

## 商标与平台名称

文中出现的平台与模型名称（包括但不限于 MiniMax、Seedance、即梦、Kling、Veo、
Runway、Luma、ComfyUI 等）均为各自权利人的商标或产品名称，仅用于兼容性说明与
方法描述，不表示任何形式的合作、授权或背书。具体字段、参数、额度与许可条款以
各平台官方文档为准。

## 硬件与环境记录

`技术资产_通用.md`、`技术资产_H3.md`、`技术资产_ComfyUI.md`、`能力登记.md` 以及各适配资料中的硬件型号、地址示例、机时数字、
分辨率与耗时，均为作者本人在特定环境下的实测记录，不是对买家环境的承诺或规格
保证。买家必须按自己的硬件、软件版本与账号条件重新登记并实测后再排产。

## 第三方语料与音频

本包不包含任何第三方抓取语料、第三方研究许可音频或研究样本文件。
`05-音频/参考音色库/` 仅提供索引与授权说明文档，其中的研究样本目录不随包分发；
正式项目使用参考音时必须自行取得书面授权，并登记进项目《素材与授权台账.md》。

## 外部参考库

原体系中可选的外部参考库（独立数据项目）不随本包提供。依赖它的维护闸在未配置
时会显式打印 `N/A` 并跳过，这不影响体系本身的运行与成片流程。

## 字体

文中提到的中文字体（如方正系列）仅说明可用的字体类型。商用前必须自行购买或取得
相应字体授权，本包不附带任何字体文件。
"""
    write_text(STAGE / "声明与许可边界.md", notice)

    project_readme = """# 视频项目入口

本目录统一存放所有视频项目。每部片子一个文件夹，模板在体系根目录的 `模板/短剧项目模板/`；建项与产物路径规则以根目录 `AGENTS.md` 第六节为准。

```text
00-视频项目/
├─ README.md
└─ 《片名》/
   ├─ 00-立项/
   ├─ 01-剧本/
   ├─ 02-资产/
   ├─ 03-分镜/
   ├─ 04-镜头/
   ├─ 05-音频/
   ├─ 06-成片/
   ├─ 项目状态摘要.md
   └─ 执行清单.md
```

## 查看方法

- 看进度：进入片名目录，打开"项目状态摘要.md"和"执行清单.md"。
- 看素材：角色、场景、道具在"02-资产"，首帧在"03-分镜"，生成视频在"04-镜头"，声音在"05-音频"。
- 看交付：打开"06-成片"。
- 小样属于哪部片，就放在哪部片的对应阶段目录内，可加"小样"子目录；独立试片也要单独建项目。

这里不直接散放视频、图片、音频或临时文件。根目录的 01–07 是方法知识库，不是本片输出目录。本包不附带任何成片或素材。
"""
    (STAGE / "00-视频项目").mkdir(parents=True, exist_ok=True)
    write_text(STAGE / "00-视频项目/README.md", project_readme)


def scan_forbidden():
    hits = {}
    for p in sorted(STAGE.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in TEXT_SUFFIXES:
            continue
        rel = p.relative_to(STAGE).as_posix()
        text = read_text(p)
        low = text.lower()
        for w in FORBIDDEN:
            n = low.count(w.lower())
            if n:
                hits.setdefault(w, []).append((rel, n))
    # 山海经：仅允许作为题材词出现在登记文件里
    for p in sorted(STAGE.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in TEXT_SUFFIXES:
            continue
        rel = p.relative_to(STAGE).as_posix()
        n = read_text(p).count("山海经")
        if n:
            if rel not in ALLOWED_CONTEXT["山海经"]:
                hits.setdefault("山海经", []).append((rel, n))
            else:
                log(f"  允许保留：山海经 作为题材词出现在 {rel}（{n} 处，已人工确认）")
    return hits


def check_docs_paths():
    """docs/ 只允许出现在第三方 URL 里。"""
    bad = []
    for p in sorted(STAGE.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in TEXT_SUFFIXES:
            continue
        rel = p.relative_to(STAGE).as_posix()
        for i, line in enumerate(read_text(p).splitlines(), 1):
            if "docs/" not in line:
                continue
            if re.search(r"(?:[A-Za-z0-9.-]+\.(?:com|io|org|ai|dev|net)|://)[^\s]*docs/", line):
                continue
            bad.append(f"{rel}:{i}: {line.strip()[:90]}")
    return bad


def run_cmd(args, cwd=None):
    p = subprocess.run(args, cwd=str(cwd or STAGE), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=900)
    return p.returncode, ((p.stdout or "") + (p.stderr or ""))


def verify_runtime():
    checks = [
        ("结构校验 validate_system", [sys.executable, "tools/validate_system.py"]),
        ("hook密度 selftest", [sys.executable, "tools/check_hook_density.py", "--selftest"]),
        ("运镜结构 selftest", [sys.executable, "tools/check_shot_structure.py", "--selftest"]),
        ("风格锁 selftest", [sys.executable, "tools/check_style_lock.py", "--selftest"]),
        ("切点均质度 selftest", [sys.executable, "tools/check_shot_duration_variance.py", "--selftest"]),
        ("项目合规 selftest", [sys.executable, "tools/check_project_conformance.py", "--selftest"]),
        ("情绪词 selftest", [sys.executable, "tools/check_emotion_words.py", "--selftest"]),
        ("字幕烧录 selftest", [sys.executable, "tools/subtitle_burn.py", "--selftest"]),
        ("H3参考参数 selftest", [sys.executable, "tools/h3_ref_validator.py", "--selftest"]),
        ("文档数字 check_doc_numbers", [sys.executable, "tools/check_doc_numbers.py"]),
        ("豁免登记可解析", [sys.executable, "-c",
                          "import sys; sys.path.insert(0,'tools');"
                          "import _film_gate_waivers as w; print(w.load_waivers())"]),
    ]
    failures = []
    for name, cmd in checks:
        rc, out = run_cmd(cmd)
        tail = [x for x in out.strip().splitlines() if x.strip()]
        log(f"  {'OK  ' if rc == 0 else 'FAIL'} {name}: {tail[-1][:90] if tail else ''}")
        if rc != 0:
            failures.append((name, tail[-6:]))
    return failures


def clean_stage_artifacts():
    """自检会在暂存区生成 __pycache__ 等副产物；打包前必须清理。"""
    removed = []
    for p in sorted(STAGE.rglob("__pycache__")):
        shutil.rmtree(p, ignore_errors=True)
        removed.append(p.relative_to(STAGE).as_posix())
    for name in (".perf_tmp", ".pytest_cache"):
        q = STAGE / name
        if q.exists():
            shutil.rmtree(q, ignore_errors=True)
            removed.append(name)
    return removed


def build_zip():
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()
    files = sorted(p for p in STAGE.rglob("*")
                   if p.is_file() and "__pycache__" not in p.parts)
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in files:
            rel = p.relative_to(STAGE).as_posix()
            info = zipfile.ZipInfo(f"{TOP_DIR}/{rel}", date_time=(2026, 11, 27, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            info.flag_bits |= 0x800  # UTF-8 文件名，避免解压成乱码
            zf.writestr(info, p.read_bytes())
    return len(files), ZIP_PATH.stat().st_size


def main():
    parser = argparse.ArgumentParser(description="可重复执行的脱敏打包管线")
    parser.add_argument("--no-zip", action="store_true", help="只做暂存与校验")
    args = parser.parse_args()
    no_zip = args.no_zip
    log("== 1/7 清理 staging ==")
    if STAGE.parent.exists():
        shutil.rmtree(STAGE.parent)
    RELEASE.mkdir(parents=True, exist_ok=True)

    log("== 2/7 复制白名单到暂存区 ==")
    sources = collect_sources()
    stage_files(sources)
    log(f"  暂存 {len(sources)} 个文件 → {STAGE.relative_to(ROOT).as_posix()}")

    log("== 3/7 逐条脱敏改写 ==")
    applied = apply_spec()
    token_applied, token_totals = apply_tokens()
    fix_manifest()
    write_extras()
    n_spec = sum(applied.values())
    n_token = sum(token_applied.values())
    total = n_spec + n_token
    log(f"  定向改写 {n_spec} 条 / 全局替换 {n_token} 处；涉及 {len(set(applied) | set(token_applied))} 个文件")
    for rel in sorted(set(applied) | set(token_applied)):
        log(f"    {rel}: {applied.get(rel, 0) + token_applied.get(rel, 0)}")

    log("== 4/7 禁用词扫描 ==")
    hits = scan_forbidden()
    docs_bad = check_docs_paths()
    if hits:
        for w, lst in hits.items():
            log(f"  ✗ {w}: {sum(n for _r, n in lst)} 处")
            for rel, n in lst:
                log(f"      {rel} x{n}")
        fail("禁用词未清零")
    log("  全部禁用词 0 命中")
    if docs_bad:
        for line in docs_bad:
            log("  ✗ docs/ 非 URL 引用：" + line)
        fail("docs/ 断指针未清理")
    log("  docs/ 仅剩第三方 URL 引用")

    log("== 5/7 功能自检 ==")
    failures = verify_runtime()
    if failures:
        for name, tail in failures:
            log(f"  --- {name}")
            for line in tail:
                log("      " + line)
        fail("功能自检未通过")
    log("  功能自检全部通过")

    log("== 6/7 说明文件 ==")
    for f in ("requirements.txt", "声明与许可边界.md"):
        p = STAGE / f
        log(f"  {f}: {p.stat().st_size} bytes")

    if no_zip:
        log("== 7/7 跳过打包（--no-zip）==")
        return 0

    log("== 7/7 打包 zip ==")
    removed = clean_stage_artifacts()
    if removed:
        log("  清理自检副产物：" + "、".join(removed))
    n_files, size = build_zip()
    log(f"  {ZIP_PATH.name}: {n_files} 个文件, {size / 1024:.1f} KB")
    log(f"  路径：{ZIP_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
