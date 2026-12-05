# rwmod 设计系统（蓝白极简，2026-12）

> 状态：0.9.0 起生效。所有 React 面板必须遵守本文件，不再各自写 inline 颜色/阴影。
> 参考方向：unified operational stream + borderless grouping + calm idle states
> （无卡片墙、1px 细线分层、单一强调色）。

## 1. 原则

1. **一个强调色**：蓝色只出现在主操作、当前选中、链接和焦点环。其余全部用中性灰阶。
2. **靠留白和线分层，不靠阴影**：面板背景 `--surface`，分区用 1px `--line`，不堆卡片。
3. **层级用字号和字重表达**：11 元信息 / 12 辅助 / 13 正文 / 15 标题 / 24 数字。
4. **安静的空闲态**：正常状态不抢眼；只有 warn / danger 用语义色。
5. **列表优先**：能用行式列表就不用卡片网格；行高 32–40px，hover 只变背景。
6. **禁止**：inline 写死颜色（`#xxx`）、`box-shadow` 装饰、大于 6px 的圆角、emoji 当按钮图标（文案里的 emoji 允许）。

## 2. 布局骨架

```
┌──────────────────────────────────────────────────────┐
│ Topbar 52px（白底 + 底部 1px 线）                      │
├──────────┬───────────────────────────────────────────┤
│ Sidebar  │ PanelHost（padding 20/24，唯一滚动区）       │
│ 208px    │                                           │
├──────────┴───────────────────────────────────────────┤
│ Console 36px 收起 / 240px 展开（事件控制台）            │
└──────────────────────────────────────────────────────┘
```

- `#app` 是 flex column；`Topbar` 固定 52，`.main` 是 `flex:1; min-height:0`，`Console` 在最后。
- 只有 `.panel` 和 `.console__body` 滚动，`body` 永不滚动。

## 3. Tokens

全部在 `frontend/src/styles/tokens.css`。组件只用变量，不写字面量。

| 类别 | 变量 | 用途 |
|---|---|---|
| 背景 | `--bg` `--surface` `--surface-2` | 页面 / 卡片 / 侧栏 |
| 线 | `--line` `--line-strong` | 1px 分隔 / 输入框边框 |
| 文字 | `--text` `--text-dim` `--text-mute` | 正文 / 次要 / 元信息 |
| 蓝 | `--blue` `--blue-600` `--blue-50` `--blue-100` | 主操作 / hover / 选中底 / 焦点环 |
| 语义 | `--success` `--warning` `--danger` + `--*-bg` | 状态 |
| 间距 | `--sp-1..--sp-6` = 4/8/12/16/24/32 | 一律从这里取 |
| 字号 | `--fs-11..--fs-24` | 见原则 3 |
| 圆角 | `--radius-xs/sm/md` = 2/4/6 | 控件 4，弹层 6 |
| 尺寸 | `--topbar-h` `--sidebar-w` `--console-h` `--console-open-h` | 骨架 |

兼容别名（`--card` `--gray` `--gray-text` `--border` `--green` 等）保留，供尚未迁移的面板过渡；新代码不要用。

## 4. 组件契约

### 按钮

```html
<button class="btn btn-primary">主操作</button>
<button class="btn btn-ghost">次要</button>
<button class="btn btn-danger">危险</button>
<button class="btn btn-sm btn-ghost">小号</button>
```

- `btn-primary`：蓝底白字，每个视图最多一个。
- `btn-ghost`：透明底 + 1px 线，hover 变 `--surface-2`。
- `btn-danger`：白底红线红字（不用整块红）。
- 禁止二次包装出 `.btn-accent` 之外的新颜色类。

### 输入

```html
<label class="field">
  <span class="field__label">Workshop ID</span>
  <input class="input" />
</label>
```

- `.input` / `.select` / `.textarea` 高 32px，1px 线，focus 时 `box-shadow: 0 0 0 2px var(--blue-100)`。
- 表单行用 `.form-row`（横向）/ `.form-group`（纵向）。

### 卡片与分区

- `.card`：`--surface` + 1px `--line` + 4px 圆角，**无阴影**。只用于真正独立的信息块。
- 面板顶层用 `.panel__head`（标题 + 操作）+ `.panel__body`，不要每块都套 card。
- 分区标题 `.section-title`：11px、大写、`letter-spacing:.08em`、`--text-mute`。

### 列表

```html
<div class="list">
  <div class="list-row" data-active="1">
    <div class="list-row__main">名称</div>
    <div class="list-row__meta">元信息</div>
  </div>
</div>
```

行高 36px，底边 1px `--line`，hover `--surface-2`，选中 `--blue-50`。行内小标签用 `.badge`。

### 状态组件

- `.empty-state` / `.loading-state` / `.error-state` 保留现有结构，只通过变量换肤。
- 内联提示用 `.badge--success|warn|danger|info|muted`，不要新造颜色。

### 事件控制台

```html
<footer class="console" data-open="false">
  <div class="console__bar">
    <span class="console__chevron">›</span>
    <span class="console__dot" data-level="success"></span>
    <span class="console__latest">已启用 3 个 Mod</span>
    <span class="console__spacer"></span>
    <span class="console__unread">2</span>
    <span class="console__meta">128 条</span>
  </div>
  <div class="console__body">
    <div class="console__item" data-level="error" data-category="download">
      <time class="console__time">14:03:12</time>
      <span class="console__cat">下载</span>
      <span class="console__msg">...</span>
    </div>
  </div>
</footer>
```

- 收起 36px，只显示最新一条 + 未读数；展开 240px，`role="log"`。
- `data-level` 取值 `info|success|warn|error`；`data-category` 取值 `notify|queue|update|download|connection|history|system`。
- 开合状态存 `localStorage["rwmod-console-open"]`，默认收起。
- 快捷键 `Ctrl+`` 切换。

## 5. 文件所有权

| 文件 | 负责人 |
|---|---|
| `styles/tokens.css` `styles/base.css` `styles/layout.css` | 主代理 |
| `styles/panels-a.css` + 概览/获取 6 面板 | 面板代理 A |
| `styles/panels-b.css` + 整理/数据/系统 9 面板 | 面板代理 B |

面板代理只改自己名下的 `.tsx` 和 `.css`；需要新的全局 token 先提出来，不要私自在面板 CSS 里写色值。

## 6. 迁移检查

- 面板里不允许出现 `style={{ color: ... }}` / `background: "#..."`；布局微调可以用 inline 的 `flex` / `gap`，颜色和边框一律用 class。
- `frontend/src/api/generated.ts` 由 `npm run gen:api` 生成，不要手改。
- E2E 依赖的 `data-testid` 一律保留；删改 testid 前先跑 `npm run test:e2e`。
