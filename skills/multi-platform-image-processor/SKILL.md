---
name: multi-platform-image-processor
description: 全自动处理单个商品图片数据包，优先读取飞书多维表产品资料、由 NAS Excel 补缺，检查并修正详情页中文面料，生成六平台图片以及合格证图、吊牌图和尺码图，并完成内部质检。
metadata:
  version: "2.3.7"
---

# 多平台图片处理

## 输入

业务用户提供产品目录或其中的数据包路径。产品目录可以直接包含素材目录，也可以在下层使用“数据包”目录。目录名能够唯一识别产品货号时直接使用；否则补充产品货号。产品名称用于同货号候选复核。

素材分类目录支持 [目录别名配置](scripts/config/source_directory_aliases.json) 中的同级名称，英文忽略大小写。标准名称优先，其次按配置顺序读取；同类目录存在多个候选时记录警告，由 Agent 确认实际素材范围。视觉计划使用实际源文件相对路径，平台输出目录使用标准名称。

## 环境准备

安装 `lark-cli` 并完成用户身份授权，需能读取两张产品资料表、产品SPU档案及其中的合格证电子版附件。首次由 Agent 自动定位指定原表，保留已有的本地配置。仅电子版为空或查无该款时，合格证才需共享盘和 Windows BarTender。

在 `scripts/` 目录执行：

```powershell
uv sync
.venv\Scripts\python.exe -m common.certificate_source --check-source
.venv\Scripts\python.exe init.py
```

首次搜索失败时，Agent 使用用户提供的商品信息表原链接执行 `uv run python -m common.certificate_source --setup-url "飞书原表链接"`。已有链接直接使用，不要求用户查表 ID。找不到表、未授权和字段异常均需说明原因，不得当作缺图。切勿提交本机配置和运行结果。

## 执行

```powershell
.venv\Scripts\python.exe main.py --source "产品数据包路径" --context "内部视觉上下文路径"
```

Agent 须按下方视觉复核说明先生成内部视觉上下文。

公开可选参数：

- `--output`：最终输出根目录。
- `--product-code`：产品货号。
- `--product-name`：产品名称。

Agent 在执行前生成内部视觉上下文，业务用户无需提供视觉定位参数。

## 固定流程

1. 先看本包详情里的货号和品名，按 [取图规则](references/business_rules.md) 与飞书核对。若目录货号写错，详情货号与品名须和飞书唯一匹配，采用核实后的货号。按码表、款表、NAS Excel 的优先级补齐产品资料。
2. 同货号共用飞书合格证电子版，包括成人包和亲子包。保留证上代表规格，分别使用当前包的实际尺码表。按 [视觉复核](references/visual_review.md) 记录图上货号与附件指纹。仅电子版缺失时匹配 NAS BarTender 文件。
3. 依据选定资料的完整中文面料检查和修正详情页。
4. 识别详情页模块及连续分组，定位京东、唯品会搭配图销售备注，按平台规则排序并拆分连体图。
5. 生成六平台图片。
6. 生成合格证图、吊牌图和尺码图。
7. main.py 成功只表示图片已暂存。Agent 必须继续按[核验与发布](references/output_contract.md)逐项看图、填写本次 review.json，执行 `uv run python -m workflows.finish_review --run-id "本次运行ID"`。不要让业务用户填表或执行第二条命令。
8. 仅核验命令成功且最终目录存在才报告完成。能自行修正的问题修正后重跑。无法唯一确认或资料缺失，明确报错停该款，批量任务继续其他款。逐款说明货号、品名、失败环节、实际查到的内容和下一步。不得把未交付说成部分交付，不给用户留待复核清单。

原始产品素材只读。Agent 直接读取产品目录或数据包目录；六平台产物在 Skill 内部运行目录生成并验收，通过后整体发布一个带时间戳的产品交付目录。唯一完整报告、逐图明细、日志和模型候选图保存在 Skill 内部。Agent 保存内部核验依据，结论在 Codex 页面说明，产品交付目录只包含业务产物。

## 规则索引

- 输入目录树：[input_structure.md](references/input_structure.md)
- 六平台转换规则：[platform_rules.md](references/platform_rules.md)
- 多维表、NAS 补缺、面料、BarTender 和业务图片：[business_rules.md](references/business_rules.md)
- Agent 视觉定位与复核：[visual_review.md](references/visual_review.md)
- 交付目录、内部报告和完成状态：[output_contract.md](references/output_contract.md)

## 完成要求

- 已核实产品资料及合格证来源，告知用户使用电子版或回退原因。
- 详情页面料与选定产品资料的中文原文一致。
- 六平台目录与三张业务图片完整。
- 图片尺寸、格式、透明通道、文件大小和命名符合规则。
- Agent 完成详情模块、站外去字、透明图、面料、尺码表和业务图片复核。
- 内部完整报告没有未解决失败项。
