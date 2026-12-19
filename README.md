# doc-image-batch — 文档与图片批处理（MarkItDown + PyMuPDF + rembg）

手头一堆 PDF、Word、PPT、Excel、网页、CSV，想一次转成干净的 Markdown？
一堆商品图/人像图，想批量去背、裁边、统一比例尺寸、换底色、出预览拼图？
每个文件都要打开、复制、另存、换工具点一遍，几十个文件就要弄一下午，还经常漏掉或弄坏原文件。

这个 Skill 把「文档与图片批处理」做成一条能自动跑的流水线：
**格式盘点 → 批量文档转 Markdown（+ PDF 抽图）→ PDF 页面渲染成图片 → 批量抠图/裁边/缩放/比例/拼图 → 质检与排障**。
每一步都有脚本和过检条件，单个文件损坏只记录在清单里、不会中断整批任务。

## 它解决什么

- PDF / DOCX / PPTX / XLSX / HTML / CSV / TXT 格式混杂，一个个转换太慢，排版还乱
- 想把一批文档合并成一份带目录的 Markdown，方便丢给 AI 阅读或做知识库
- PDF 里夹着图片，转 Markdown 时丢了，或者需要把整页渲染成图才能看清版式/图表
- PDF 页数多，手动截图又糊又不齐：要按页范围、DPI、PNG/JPG 批量导出
- 图片背景杂乱，在线抠图网站一张张传太慢，还担心资料外泄
- 抠完图四周留一圈透明空白，发到不同平台比例不对、尺寸超限
- 同一批图要输出多种规格（1:1 商品主图、9:16 竖屏、16:9 封面、白底 JPG）
- 批处理完懒得一张张检查：需要带文件名标签的缩略图拼版（contact sheet）一眼过检
- 一个文件损坏/加密就让整个脚本崩掉，前面的活白干

## 安装

把下面这句发给你的 Agent（Claude Code / Codex / Antigravity 等支持 Skill 的工具）：

```text
帮我安装这个 Skill：https://github.com/liufeng233/doc-image-batch
装到你的 skills 目录，装完告诉我它会在什么情况下被触发，并跑一遍 scripts/install.sh。
```

或手动克隆到 skills 目录（文件夹名必须与 Skill 名一致），然后重启工具让它重新扫描：

```bash
git clone https://github.com/liufeng233/doc-image-batch \
  ~/.agents/skills/doc-image-batch
cd ~/.agents/skills/doc-image-batch
bash scripts/install.sh
```

`install.sh` 会检查 / 做的事：

1. `python3`（≥ 3.9）
2. 在仓库内创建 `.venv` 并安装 `scripts/requirements.txt`：
   `markitdown[pdf,docx,pptx,xlsx]`、`pymupdf`、`rembg[cpu,cli]`、`Pillow`
3. 验证 import 并打印版本号（markitdown / pymupdf / Pillow / rembg）

也支持 `--system-pip`（用 `pip --user` 安装）、`--skip-python-deps` 和 `--help`。

装完后用 venv 里的 Python 运行脚本即可：

```bash
source .venv/bin/activate          # 或者直接写 .venv/bin/python
python scripts/doc_to_md.py --help
python scripts/pdf_to_images.py --help
python scripts/image_batch.py --help
```

> 说明：不需要装 ffmpeg / LibreOffice 等系统二进制，默认安装是轻量的 CPU 版（不拉 2GB+ 的 PyTorch/Docling）。
> `image_batch.py --cutout` 首次使用某个 rembg 模型时会下载权重（`u2net` 约 168 MB）到 `~/.u2net`
> （可用环境变量 `U2NET_HOME` 改位置）；想更快更小可以 `--model u2netp`（约 4.7 MB）或 `--model silueta`（约 43 MB）。
> `--alpha-matting` 更精细但需要 2GB 以上空闲内存（pymatting 求解器），内存不足时请去掉该参数。

## 五阶段流水线（SKILL.md 有完整 Agent 指令）

1. **格式盘点与分流**：清点输入文件类型（文档 / PDF / 图片），决定每个文件走哪条脚本、
   输出目录放哪，先看清有多少文件、哪些是扫描件或损坏文件
2. **批量文档转 Markdown（`doc_to_md.py`）**：`markitdown` 批量转换 `.pdf`/`.docx`/`.pptx`/`.xlsx`/`.html`/`.csv`/`.txt`
   → 输出同名 `.md` + `doc_manifest.json`；支持 `--recursive`、`--combine`（合并成带目录的 `combined.md`）、
   `--skip-existing`、`--max-chars`（超长截断）、`--extract-images`（抽取 PDF 内嵌图片到 `<name>_images/`）、`--json`；
   单个文件损坏只记入清单 `items[].error`，整批继续、退出码仍为 0
3. **PDF 页面渲染（`pdf_to_images.py`）**：`pymupdf` 把 PDF 每页渲染成 `page_001.png` 等图片，
   支持 `--pages 1-5` / `all`、`--dpi 150`、`--format png|jpg|webp`、`--quality`、`--prefix`、`--recursive`、
   `--skip-existing`、`--json`，输出 `pages_manifest.json`；损坏/加密 PDF 只记录错误不中断
4. **批量图片处理（`image_batch.py`）**：`rembg + Pillow` 一条命令组合：
   `--cutout`（AI 去背，`--model` 选模型，`--alpha-matting` 细边缘）、`--trim`（自动裁掉透明/纯色边框）、
   `--resize WxH` / `--max-side N` / `--aspect 1:1|9:16|16:9|4:3`（`--fit contain|cover`）、
   `--bg <#RRGGBB|transparent>`、`--format png|webp|jpg`、`--quality`、`--prefix`、`--recursive`、`--skip-existing`、
   `--contact-sheet <path>`（带文件名标签的缩略图拼版），输出 `images_manifest.json`
5. **质检与排障**：核对三份 manifest 的统计与尺寸；用 `read_file` / 看图工具目检
   `contact_sheet.png`、渲染出的 PDF 页面和抽出的图片；常见问题对照表（缺依赖、模型下载失败、
   透明底变白、比例/尺寸不对、PDF 损坏/加密等）

## 复制即用的 CLI 示例

### 1) 批量文档转 Markdown（`doc_to_md.py`）

```bash
# 单个文件
python scripts/doc_to_md.py report.pdf -o out/md

# 整个文件夹（递归），合并成一份带目录的 combined.md，并抽取 PDF 内嵌图片
python scripts/doc_to_md.py docs/ -o out/md --recursive --combine --extract-images

# 只转不合并；已转过的跳过；每篇最多保留 20000 字符
python scripts/doc_to_md.py docs/ -o out/md --recursive --skip-existing --max-chars 20000

# 自定义合并文件名 + 机器可读 JSON 输出到 stdout
python scripts/doc_to_md.py docs/ -o out/md --combine --combine-name all_docs.md --json

# 忽略 PDF 里小于 64px 的装饰性小图
python scripts/doc_to_md.py docs/ -o out/md --recursive --extract-images --min-image-px 64
```

产出：

```text
out/md/
├── combined.md            # --combine 时生成：目录 + 全部文档
├── doc_manifest.json      # 机读清单：每个文件的状态、字符数、抽图列表、错误信息
├── report.md              # 与原文件同名的 .md（子目录结构保留）
├── report_images/         # --extract-images 时生成：page001_img01.png …
└── sub/deck.md
```

### 2) PDF 页面渲染成图片（`pdf_to_images.py`）

```bash
# 全部页面，150 DPI，PNG
python scripts/pdf_to_images.py report.pdf --dpi 150 --out out/pages

# 只导第 1-5 页和第 8 页，JPG 质量 85，200 DPI
python scripts/pdf_to_images.py deck.pdf --pages 1-5,8 --dpi 200 --format jpg --quality 85 -o out/pages

# 整个文件夹递归处理（每个 PDF 一个子目录）
python scripts/pdf_to_images.py docs/ --recursive --dpi 100 -o out/pages

# 页码范围支持“到末尾”：4- 表示第 4 页到最后一页
python scripts/pdf_to_images.py report.pdf --pages 2,4- -o out/pages

# 已渲染过的页面跳过；JSON 输出
python scripts/pdf_to_images.py report.pdf -o out/pages --skip-existing --json
```

产出：

```text
out/pages/                 # 单个 PDF 时图片直接在 out 下
├── page_001.png           # 可用 --prefix page_ 改名
├── page_002.png
└── pages_manifest.json    # 每个 PDF 的页数、每张图的宽高、DPI、字节数
```

> 多个 PDF 或文件夹输入时，每个 PDF 渲染到 `out/pages/<文件名>/` 子目录，避免重名覆盖。

### 3) 批量图片处理（`image_batch.py`）

```bash
# 一键组合：AI 抠图 → 裁掉透明边 → 1:1 透明 PNG → 带标签缩略图拼版
python scripts/image_batch.py photos/ --cutout --trim --aspect 1:1 \
  --format png --contact-sheet out/images/contact_sheet.png -o out/images

# 白底商品图：抠图 + 限制最长边 1024 + 800x800 画布 contain + JPG
python scripts/image_batch.py assets/ --cutout --trim --resize 800x800 --fit contain \
  --bg "#FFFFFF" --format jpg --quality 90 --prefix card_ -o out/products

# 9:16 竖屏封面：最长边 1920，cover 裁切填满，WebP
python scripts/image_batch.py hero.jpg --aspect 9:16 --max-side 1920 --fit cover \
  --format webp --quality 88 -o out/stories

# 只裁掉透明/纯色边框：扫描件、截图批量裁白边
python scripts/image_batch.py scans/ --trim --skip-existing -o out/trimmed

# 抠图 + 细边缘（头发/毛边，需 ≥2GB 空闲内存）
python scripts/image_batch.py portrait.jpg --cutout --alpha-matting --post-process-mask -o out/cutouts

# 递归处理子目录、加前缀、跳过已存在、JSON 输出
python scripts/image_batch.py shop/ --recursive --cutout --trim --aspect 1:1 \
  --prefix prod_ --skip-existing --json -o out/shop

# 查看可选 rembg 模型
python scripts/image_batch.py --list-models
```

处理顺序固定为：**cutout 去背 → trim 裁边 → canvas 画布（aspect / resize / max-side，contain 或 cover）→ 背景合成/压平 → 保存 → contact sheet**。

产出：

```text
out/images/
├── contact_sheet.png      # --contact-sheet 指定路径；棋盘格底表示透明区域，每格带序号和文件名
├── face_front.png         # 处理后的图片（文件名 = prefix + 原名 + 格式后缀）
├── face_eat.png
└── images_manifest.json   # 每张图的输入/输出尺寸、模式、裁剪框、画布、字节数、错误信息
```

`--aspect` 与尺寸参数怎么配合：

| 参数组合 | 结果画布 |
|----------|----------|
| `--resize 800x600` | 精确 800×600（与 `--aspect` 冲突时以 `--resize` 为准并警告） |
| `--aspect 1:1`（不给尺寸） | 正方形，长边 = 裁剪后图片的长边（不放大） |
| `--aspect 9:16 --max-side 1920` | 1080×1920（长边不超过 1920；默认不放大，`--allow-upscale` 可放大） |
| `--max-side 1024`（不给比例） | 等比缩放，最长边 1024，不改变比例 |

`--fit`：`contain`（默认，完整保留主体，空余部分用透明或 `--bg` 颜色填充）或 `cover`（等比放大填满画布后居中裁切）。
`--bg`：`#RRGGBB`（或 `white` 等颜色名、`#RRGGBBAA`、`r,g,b`）合成到纯色底；`transparent` 保留透明通道
（PNG/WebP 支持；JPG 没有透明通道，会自动压平到白底并给出提示）。

### 4) 质检与查看结果

```bash
# 三份清单的统计摘要
python - <<'PY'
import json
for p in ["out/md/doc_manifest.json", "out/pages/pages_manifest.json", "out/images/images_manifest.json"]:
    m = json.load(open(p)); print(p, "->", m.get("summary"))
PY

# 拼接图 / 清单字段速查
python - <<'PY'
import json
m = json.load(open("out/images/images_manifest.json"))
print(m["summary"], m.get("contact_sheet_path"))
for it in m["items"]:
    print(it["input_relative"], it["status"], it["result"], it["error"])
PY
```

## 常见问题速查（完整表见 SKILL.md 第 5 阶段）

| 现象 | 原因 / 解决 |
|------|-------------|
| `markitdown is not installed` / `No module named pymupdf` | 没用 venv 里的 Python：`bash scripts/install.sh` 后改用 `.venv/bin/python scripts/...` |
| 某个 PDF 在清单里是 `error` | 文件损坏或加密，错误已隔离在 `doc_manifest.json`，其他文件不受影响；加密文件请先去除密码 |
| PDF 转 Markdown 没有图片内容 | MarkItDown 只提取文字；用 `--extract-images` 抽内嵌图，或 `pdf_to_images.py` 渲染整页 |
| `--combine` 后的目录链接点不动 | 查看器不支持 HTML 锚点；用 Typora / VS Code / GitHub 预览，或直接按标题查找 |
| rembg 下载模型失败 | 检查网络（权重来自 GitHub Release）；换小模型 `--model u2netp` / `silueta`；缓存位于 `~/.u2net` 或 `$U2NET_HOME` |
| 抠图边缘有白边/锯齿 | 加 `--alpha-matting`（需 ≥2GB 内存）或 `--post-process-mask`；产品图试 `--model isnet-general-use` |
| `--aspect` 后主体被裁掉 | 默认 `contain` 不会裁主体；若用了 `--fit cover`，改为 `contain` 或调 `--fit`/构图 |
| 透明 PNG 变没了 / 变白 | 输出选了 `--format jpg`（无透明通道），改 `--format png` 或 `webp` |
| 尺寸/比例和预期不符 | 看 `images_manifest.json` 的 `canvas` 字段；`--resize` 优先于 `--aspect`，`--max-side` 默认不放大 |
| 拼图里中文文件名变 `?` | 系统缺少中文字体；安装 Noto Sans CJK / 文泉驿，或忽略（拼图序号仍有效） |

## 姐妹 Skill

- [anchor-drift-check](https://github.com/liufeng233/anchor-drift-check) — AI 生图/视频查漂移：
  逐帧对锚点验脸，比例先于五官。批处理前需要统一角色参考图时配合使用。
- [video-remix-pipeline](https://github.com/liufeng233/video-remix-pipeline) — 视频二创流水线：
  参考片拆解、素材抠图、多片段合成、成片质检（它的 `cutout_batch.py` 负责视频素材抠图，
  本 Skill 侧重文档转换与通用图片批处理）。
- [trend-radar-skill](https://github.com/liufeng233/trend-radar-skill) — 情报与选题监控：
  RSSHub + 每日热榜雷达，输出选题简报与卡片。
- [web-game-starter](https://github.com/liufeng233/web-game-starter) — 网页小游戏脚手架：
  模板化生成与改皮、自动验证。

## 目录结构

```text
doc-image-batch/
├── LICENSE
├── README.md
├── SKILL.md
├── examples/
│   ├── manifest.example.json      # 三份 manifest 的真实结构示例
│   ├── sample.csv                 # 最小 CSV 测试样例
│   ├── sample.html                # 最小 HTML 测试样例
│   └── workflow.example.md        # 一次完整批处理会话示例
└── scripts/
    ├── doc_to_md.py               # 批量文档 → Markdown（+ PDF 抽图、合并）
    ├── pdf_to_images.py           # PDF 页面 → PNG/JPG/WebP
    ├── image_batch.py             # 批量抠图 / 裁边 / 缩放 / 比例 / 拼图
    ├── install.sh
    └── requirements.txt
```

## 来历

整理资料时，PDF、Word、表格、网页堆在一个文件夹里，手动另存 Markdown 慢且容易漏；
做图时背景图、商品图、人像图要批量去背、裁边、换成 1:1 或 9:16，在线工具一张张点还担心隐私。
于是把「格式盘点 → 文档转 Markdown → PDF 渲染 → 图片批处理 → 质检」做成这条可复现的本地流水线：
所有文件都在本机处理、不上传任何第三方服务，单个文件损坏也不会拖垮整批任务。

## License

MIT。随便用，欢迎提 issue 说说你的批处理踩坑经历。
