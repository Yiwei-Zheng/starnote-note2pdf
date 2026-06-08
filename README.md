# StarNote Note to PDF

[English](README_EN.md) | 中文 | [免责声明](DISCLAIMER.md)

将 StarNote 导出的单个 `.note` 文件或完整备份转换为清晰、可编辑的矢量 PDF。

转换器会尽量保留原始 PDF 页面、页面顺序、彩色笔迹、透明度、笔压和直线图形。原始 PDF 与笔迹不会被栅格化，因此原文仍可选择，笔迹放大后也能保持清晰。

## 功能

- 将单个 StarNote `.note` 转换为 PDF
- 按客户端目录结构批量转换完整 StarNote 备份
- 恢复 A4、Letter 等不同页面尺寸上的笔迹位置
- 恢复彩色自由笔迹、透明度、笔宽、笔压和直线
- 将每笔笔迹保存为独立 PDF annotation，便于选择、移动或删除
- 查询单个 `.note` 或备份内笔记在 StarNote 客户端中的路径
- 支持备份中没有内嵌 PDF 的纯手写笔记

## 安装

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
```

主要依赖：

- [PyMuPDF](https://pymupdf.readthedocs.io/)
- [pikepdf](https://pikepdf.readthedocs.io/)

## 转换单个笔记

### Python API

```python
from starnote2pdf import starnote2pdf

starnote2pdf("input.note", "output.pdf")
```

函数签名：

```python
starnote2pdf(note_path, pdf_path)
```

输出目录不存在时会自动创建。

### 命令行

```powershell
.\.venv\Scripts\python starnote2pdf.py input.note output.pdf
```

## 查询单个笔记的客户端路径

```python
from starnote2pdf import get_starnote_client_path

path = get_starnote_client_path("input.note")
print(path)
```

`get_starnote_client_path()` 会读取目标 `.note` 的文件夹 ID，并扫描目标文件同目录下的其他 `.note`，尝试补全祖先文件夹名称。若相关祖先记录不存在，返回路径可能不完整。

## 处理完整备份

完整 StarNote 备份也是 `.note` 文件，但外层备份中包含多个独立笔记、完整文件夹元数据和其他用户数据。

### 批量转换并恢复目录树

```python
from starnote_backup import backup2pdf

result = backup2pdf(
    backup_file_path="backup.note",
    root="output",
)

print(result.converted)
print(result.failed)
```

`backup2pdf()` 会：

- 在 `root` 下重建 StarNote 客户端文件夹树
- 将备份内所有笔记转换到对应目录
- 自动处理 Windows 非法文件名和同名冲突
- 为纯手写笔记创建空白底页并恢复笔迹
- 在单个笔记失败时继续转换其余笔记

返回值为 `BackupConversionResult`：

```python
result.converted  # {备份内 .note 文件名: 输出 PDF 路径}
result.failed     # {备份内 .note 文件名: 失败原因}
```

命令行调用：

```powershell
.\.venv\Scripts\python starnote_backup.py backup.note --to-pdf output
```

### 分析备份

```python
from starnote_backup import (
    analyze_starnote_backup,
    get_backup_note_paths,
    get_note_path_from_backup,
)

items = analyze_starnote_backup("backup.note")
paths = get_backup_note_paths("backup.note")
path = get_note_path_from_backup("backup.note", "example.note")
```

对应命令行：

```powershell
# 查看文件树
.\.venv\Scripts\python starnote_backup.py backup.note

# 输出 JSON
.\.venv\Scripts\python starnote_backup.py backup.note --json

# 查询指定笔记路径
.\.venv\Scripts\python starnote_backup.py backup.note --note example.note
```

## 转换说明

- 自由笔迹使用贝塞尔圆形笔刷采样和连续连接生成，不是低精度折线或位图。
- 笔迹以独立 `/Stamp` annotation 保存，直线以 `/Line` annotation 保存。
- `stash` 中的历史记录以及被隐藏或删除的 shape 不会导出。
- 备份批量转换支持 StarNote 使用的标准 UUID 和无连字符 32 位页面 ID。
- 如果内嵌 PDF 损坏但存在可恢复笔迹，备份转换会尝试使用空白底页保留笔迹。
- 如果内嵌 PDF 损坏且没有可恢复笔迹，该笔记会记录在 `result.failed` 中。

## 当前限制

- 当前主要恢复自由笔迹和直线，其他 StarNote 图形类型可能不会导出。
- PDF 的对象顺序、压缩方式和元数据与官方导出不同，因此文件哈希不会一致。
- 转换依赖 StarNote 当前使用的内部格式；客户端更新后可能需要适配。

## 免责声明

本项目用于帮助用户转换其本人合法取得、本人有权访问和处理的 StarNote 数据，以实现个人备份、数据迁移和格式转换。本项目不提供绕过加密、数字版权管理、访问控制、账号权限或其他技术保护措施的功能。

使用者应确保其对输入数据及其中包含的文字、图片、PDF、个人信息和其他内容拥有合法处理权限，并自行承担转换、保存、传播或公开这些内容所产生的责任。请勿使用本项目处理非法取得的数据、侵犯第三方权益、泄露个人信息或从事其他违法活动。

本项目与 StarNote 及其开发者、运营者不存在隶属、授权或背书关系。“StarNote”及相关名称、商标和软件权利归其各自权利人所有。本项目按现状提供，不保证适用于任何特定目的，也不构成法律意见。

完整内容请阅读 [DISCLAIMER.md](DISCLAIMER.md)。如计划公开发布、商业使用或处理他人数据，建议先咨询具有资质的中国法律专业人士。
