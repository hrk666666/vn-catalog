# vn-catalog

VN 引擎（Galgame 手环）手机端的**内容分发清单**仓库。

只放清单与图片等元数据，**不放游戏本体**：加密包 `.vpkg` 通过网盘外链分发，App 只跳浏览器，用户下载后手动导入。

## 目录布局

```
version.json                版本指针（唯一固定 URL，发布时覆盖）
catalog.<hash8>.json        内容寻址清单（每次发布新文件，不覆盖旧文件）
games/<gameId>/
  meta.<hash8>.json         作品详情（简介、角色、CG 列表…）
  cover.<hash8>.webp        封面
  cg/<name>.<hash8>.webp    游戏内插图
source/catalog.json         唯一需要手工编辑的源文件
scripts/publish.py          发布脚本（校验 → 生成 → 提交 → purge）
```

`<hash8>` 是文件内容的 BLAKE3 十六进制前 8 位，与文件名绑定：内容变则文件名变，因此**所有内容 URL 永不变**，任何 CDN 缓存都不会返回旧内容。

## version.json

```json
{
  "schema": 2,
  "v": 3,
  "sha": "9f1c0a0…（发布该清单的 commit）",
  "file": "catalog.3ae7d805.json",
  "updated": "2026-12-19"
}
```

- `v`：单调递增整数。客户端多镜像并发拉取，在 300ms 窗口内取 `v` 最大者，避免「响应快但缓存旧」的镜像胜出。
- `sha`：清单所在 commit。客户端用 `ref=sha` 拉内容文件，锁死缓存。
- `file`：清单文件名。客户端优先用它（缺省回退 `catalog.<sha前8位>.json`，兼容早期版本）。

## catalog.<hash8>.json（schema 2）

```json
{
  "schema": 2,
  "updated": "2026-12-19",
  "games": [
    {
      "id": "senren-banka",
      "title": "千恋＊万花",
      "tags": ["恋爱", " ADV"],
      "cover": "games/senren-banka/cover.1a2b3c4d.webp",
      "metaUrl": "games/senren-banka/meta.9e8d7c6b.json",
      "latestVersion": "1.0.0",
      "packageUrl": "https://pan.quark.cn/s/xxxx",
      "minEngine": "26.6.1",
      "package": {
        "size": 52428800,
        "blake3": "…64位十六进制…",
        "fileCount": 128,
        "encryption": "aes-256-zip-ae2",
        "keyId": "k01"
      }
    }
  ]
}
```

| 字段 | 含义 |
|---|---|
| `cover` / `metaUrl` | 仓库内相对路径，必须内容寻址命名且与文件实际 hash 一致 |
| `packageUrl` | 网盘外链，仅用于跳浏览器（App 不解析、不直连） |
| `package.keyId` | 与 `gameId` 一起派生包口令（`BLAKE3 derive_key`），不写明文口令 |
| `package.size` / `blake3` | 校验 `.vpkg` 完整性；`fileCount` 供导入前估算 |

### app（可选）：应用更新

手机端「检查更新」读取的对象；`url` 同样是网盘外链（App 只跳浏览器下载 APK）。

```json
"app": {
  "package": "com.hrk.vn.band",
  "versionName": "1.1.0",
  "versionCode": 2,
  "minSupportedVersionCode": 1,
  "url": "https://pan.quark.cn/s/xxxx",
  "publishedAt": "2026-12-20",
  "notes": "## 更新内容\n\n- Markdown 更新日志"
}
```

| 字段 | 含义 |
|---|---|
| `versionCode` | 与 App 内置版本比较，大于当前版本才提示更新 |
| `minSupportedVersionCode` | 低于该值的客户端强制更新（`0` 表示不设下限） |
| `force` | 可选布尔；`true` 时不论版本下限都强制更新 |
| `notes` | Markdown 更新日志，客户端直接渲染 |
| `url` | 新版本 APK 的网盘外链 |

### notices（可选）：公告

公告正文是 Markdown；按钮完全由清单自定义（最多 4 个），客户端只解释 `action` 语义。

```json
"notices": [
  {
    "id": "launch-1.0.0",
    "title": "1.0.0 发布",
    "body": "## 标题\n\n支持 **Markdown**、[链接](https://example.com)、列表：\n\n- 列表项",
    "publishedAt": "2026-12-20",
    "level": "important",
    "pinned": true,
    "buttons": [
      { "label": "浏览游戏库", "action": "browse", "style": "primary" },
      { "label": "检查更新", "action": "update", "style": "tonal" },
      { "label": "我知道了", "action": "dismiss", "style": "text" }
    ]
  }
]
```

| 字段 | 含义 |
|---|---|
| `id` | 公告唯一 id（客户端按它记已读） |
| `body` | Markdown 正文 |
| `level` | `info` / `important` / `critical`，决定强调色 |
| `pinned` | 置顶（排序优先） |
| `minVersionCode` / `maxVersionCode` | 可选，仅对指定版本区间的客户端可见 |
| `buttons[].action` | `link`（开外链，需 `url`）/ `browse`（切到浏览页）/ `update`（进更新页）/ `dismiss`（关闭并已读）/ `snooze`（24h 后再提醒）/ `copy`（复制 `url` 文本） |
| `buttons[].style` | `primary` / `tonal` / `text`，按钮强调层级 |

客户端行为：启动时强制更新优先（拦在门口），其次弹一条未读公告，最后弹非强制更新；
已读/稍后提醒/忽略版本状态保存在手机本地，不写回仓库。`tools/legacy/app_release.json`
是这两段的编辑源，`tools/legacy/catalog.py` 会把它合并进 `source/catalog.json`。

## 发布

```bash
# 只校验并生成 catalog.<hash8>.json（不提交）
python3 scripts/publish.py

# 提交、推送并 purge jsDelivr 的 version.json 缓存
GITHUB_TOKEN=... python3 scripts/publish.py --push
```

依赖：`blake3`（`pip install --break-system-packages blake3`）；无该库时脚本退化为 SHA-256 前 8 位，但**不要混用**（同一仓库保持同一算法）。

发布过程是两次提交：先提交新清单与图片（得到 commit `sha`），再写 `version.json` 指向它并推送。这样客户端按 `sha` 拉 `file` 一定命中。

## 约定

- 游戏本体（`.vpkg`）不入库，只给外链。
- 图片统一 WebP；封面建议 480×640 或 1:1（手环端圆形屏幕会裁切）。
- 条目 `id` 即 `gameId`，只允许 `[A-Za-z0-9_.-]`，与手环端 `manifest.json` 的 `gameId` 一致。
- 清单里的 `updated` 跟随 `source/catalog.json` 的 `updated` 写死，避免每次发布出现假变更。
