# Iceberg Data Platform Design System

Both portals, every extension and this documentation use the Iceberg Data Platform Design System. It takes the calm of the [Nothing design system](https://github.com/dominikmartn/nothing-design-skill) (black, white and type carry the screen) and the consumer clarity of the [Home Assistant design system](https://design.home-assistant.io/) (friendly pill buttons, tiles you understand at a glance, [alerts](https://contributors.home-assistant.io/design/components/alert/), sentence case and a chart palette that reads in both themes). This page is the whole system: read it before you build a screen, and hold every screen to it.

The stylesheet is [`contracts/design-system/v1/design-system.css`](https://github.com/sanderdw/iceberg-data-platform/tree/main/contracts/design-system/v1/design-system.css). Every app copies it unchanged and loads it before its own stylesheet, which keeps only what is specific to that app.

## Why this design

- **It is calm.** A data platform is busy work: tables, runs, numbers and logs. Black, white and grey carry the screen, so the few things that are coloured stand out: what you can do (blue), what went wrong (red) and the data in a chart.
- **It is clear to everyone, not only to engineers.** The first version followed Nothing closely: capitals in a monospaced font, text and the current page in brackets. It looked like an instrument panel, which suited engineers and put off everyone else. Home Assistant shows that a technical product can read like a consumer app: sentence case, plain words, buttons that look like buttons and states you see at a glance.
- **Its charts are honest.** Six colours that stay apart for people with colour vision deficiency, in light and dark, always in the same order, and a table behind every chart.
- **It shows that a UI built with AI doesn't have to look like every other one.** Much of this front-end was written with AI agents. Left to their defaults, agents produce the same look everywhere: gradients, cards with coloured left bars, a badge for everything. A written design system that every screen is held to gives a recognisable product instead.

## Principles

1. **Type and space do the work.** Group with space first, then a hairline, and only then a card. No shadows, except under a menu or a dialog.
2. **Blue is for action, held back; red is an interrupt.** A blue button or link is something you can do, in one muted fjord blue that is the same in both themes, never a glow. Red is only for an error or a consequence that can't be undone. The sky blue of an info alert is a different, brighter blue, and only ever tints an alert.
3. **Colour belongs to the value, not to the box.** A status colours its dot and its words, never a card's border or background. The one exception is an alert, whose whole point is to stand out from the page.
4. **Sentence case, plain words.** "Turn on dbt in Production?", not "ENABLE DBT [PRODUCTION]". A count in parentheses, "(3)". No text in brackets.
5. **One tonal button per view**, for the action that moves the work forward.
6. **Both themes get the same care.** Dark is the default; light is a switch in the account menu.

## Tokens

The tokens are CSS custom properties on `:root`, dark by default and overridden under `:root[data-theme='light']`. Never hard-code a value: if a token is missing, add it to the contract.

### Surfaces and text

| Token | Dark | Light | For |
|---|---|---|---|
| `--black` | <span class="swatch" style="background:#000"></span> `#000` | <span class="swatch" style="background:#f5f5f5"></span> `#f5f5f5` | The page |
| `--surface` | <span class="swatch" style="background:#111"></span> `#111` | <span class="swatch" style="background:#fff"></span> `#fff` | Cards, tiles, menus, dialogs |
| `--surface-raised` | <span class="swatch" style="background:#1a1a1a"></span> `#1a1a1a` | <span class="swatch" style="background:#f0f0f0"></span> `#f0f0f0` | Selected items, notes, filled fields |
| `--border` | `#222` | `#e8e8e8` | Hairlines and card edges |
| `--border-visible` | `#333` | `#ccc` | Outlined buttons, chips and the search field |
| `--text-display` | `#fff` | `#000` | Headings and values |
| `--text-primary` | `#e8e8e8` | `#1a1a1a` | Body text |
| `--text-secondary` | `#999` | `#666` | Help text, labels, units |
| `--text-disabled` | `#666` | `#999` | Only what is disabled, and timestamps |

### Action

One fjord blue, `#2f6f8c`, in both themes. Like Nothing, the screen stays mostly black, white and grey; the main button is a soft tint of that blue with strong blue text (tonal, as in Home Assistant), so it is clearly the action without shouting.

| Token | Dark | Light | For |
|---|---|---|---|
| `--action-quiet` | <span class="swatch" style="background:#17303c"></span> `#17303c` | <span class="swatch" style="background:#dcebf2"></span> `#dcebf2` | The primary button's fill (`--action-quiet-hover` on hover) |
| `--action-quiet-text` | <span class="swatch" style="background:#b5dcee"></span> `#b5dcee` | <span class="swatch" style="background:#0d4a62"></span> `#0d4a62` | The primary button's label |
| `--action-quiet-border` | `#23485a` | `#c2dbe6` | The primary button's hairline |
| `--action` | <span class="swatch" style="background:#2f6f8c"></span> `#2f6f8c` | <span class="swatch" style="background:#2f6f8c"></span> `#2f6f8c` | A switch that is on, a focused field, the loading bar |
| `--on-action` | `#fff` | `#fff` | The knob of a switch that is on |
| `--action-text` | <span class="swatch" style="background:#8fc0d6"></span> `#8fc0d6` | <span class="swatch" style="background:#2a6580"></span> `#2a6580` | Links and plain buttons such as *Cancel* |
| `--focus` | `#5d9ab6` | `#2f6f8c` | The focus ring |

### Status

| Token | Dark | Light | For |
|---|---|---|---|
| `--success` | <span class="swatch" style="background:#4a9e5c"></span> `#4a9e5c` | <span class="swatch" style="background:#2a7340"></span> `#2a7340` | Done, passed, healthy, on |
| `--warning` | <span class="swatch" style="background:#d4a843"></span> `#d4a843` | <span class="swatch" style="background:#7d6000"></span> `#7d6000` | Running, queued, needs attention |
| `--fail` | <span class="swatch" style="background:#ff5c63"></span> `#ff5c63` | <span class="swatch" style="background:#b8141b"></span> `#b8141b` | Failed, an error, a destructive button's label |
| `--accent` | <span class="swatch" style="background:#d71921"></span> `#d71921` | <span class="swatch" style="background:#d71921"></span> `#d71921` | The red mark: a destructive button's outline or fill |
| `--info` | <span class="swatch" style="background:#29a9eb"></span> `#29a9eb` | <span class="swatch" style="background:#0277bd"></span> `#0277bd` | An info alert's icon and tint, nothing else |
| `--success-quiet`, `--warning-quiet`, `--fail-quiet` | `#12251a`, `#2a230f`, `#2d1012` | `#e7f1ea`, `#f5eed9`, `#fbe4e5` | The circle behind a tile's icon, a destructive button's fill |

Each status text colour reaches 4.5:1 on every surface of its theme. The accent red does not on black, so text uses `--fail`. `--info` is only for alerts: its icon reaches 3:1 on its own tint in both themes, and an alert's words stay in `--text-primary`.

### Shape and type

- **Radii.** Fields 8px (`--radius-field`), tiles 12px (`--radius-tile`), cards 16px (`--radius-card`), dialogs 24px (`--radius-dialog`). Buttons, chips and the search field are pills.
- **Doto** for the page title (`h1`, `.page-title`): 2.25rem (`--title`), weight 500, on the sign-in page 3 to 3.5rem. It is the one dotted moment of a screen and what makes it recognisably Iceberg: Databases, Teams, Settings, Ask. A heading inside a chat answer is not a page title and stays in Space Grotesk.
- **Space Grotesk** for all other text: headings 500, body 400. Section headings up to 2rem (`--large`), body 1rem (`--medium`), small 0.875rem (`--small`), tiny 0.75rem (`--tiny`).
- **Space Mono** only for code, identifiers, SQL and paths (`--mono`).
- **Doto** also for the one big number on a screen (`.hero-number`), such as a KPI. Never for section headings, labels or body text. Doto's full stop and comma look alike, so a decimal such as 3.327 could read as 3,327: those two characters always come from Space Grotesk (the `unicode-range` of its `@font-face`).
- **Numbers in tables and KPIs** use tabular figures.
- **Fonts are served by the app itself**, from `/fonts/`, never from Google Fonts: the Content Security Policy blocks outside hosts. The documentation serves its own copy from `docs/assets/fonts`.

## Components

### Buttons

Home Assistant's pills, at least 44px high, in four strengths:

| Class | Looks like | For |
|---|---|---|
| `.button.primary` | Tonal: a soft blue tint, strong blue label, hairline | The one action that moves the work forward: *Approve and train*, *Create database* |
| `.button`, `.button.quiet` | Outlined, neutral | Other actions, toggles and menus: *Enable*, *Run now*, *Apps*, *Settings* |
| `.button.ghost`, `.text-button` | Blue label only | *Cancel* and minor actions |
| `.button.danger` | Red outline, red label | An action that can't be undone; `.danger.primary` adds a soft red tint, for the confirming button of a dialog |

Labels are plain verbs in sentence case. A dialog's buttons sit bottom right: a plain *Cancel*, then the action. `.icon-button` is a 44px round button with only an icon and an `aria-label`.

### Page heading

Each page starts with a `.page-heading`: the title in Doto, a `.lead` paragraph in grey below it, and the page's one tonal button on the right. The chat screens and a team's workspace build their own heading (`.workspace-heading`) around the same title, `.page-title`. An eyebrow above the title (`.eyebrow`), where one helps, is a short phrase in grey sentence case, such as "Team semantic model".

### Header

The brand on the left, the app's pages as pills (`.nav-item`), and on the right *Settings*, *Apps* and the account menu. The current page is ink: `--surface-raised` behind `--text-display`, never blue and never in brackets. Views within one page, such as a chart's views or the sections of Settings, are a segmented control (`.segmented`): pills in one outlined group, the selected one ink.

The account menu, the Apps menu and the Settings page come from [`contracts/bridge/v1/`](https://github.com/sanderdw/iceberg-data-platform/tree/main/contracts/bridge/v1).

### Cards and tiles

- **A card** (`.card`) groups related things: `--surface`, a hairline border, 16px corners, 20px padding.
- **A tile** (`.tile`) is one thing with its state, opened with one tap: an icon in a 36px circle, a name and a state in grey. A tile that is on has a neutral circle (`--surface-raised`); one that is off has an empty outlined circle and grey text. Only a tile that succeeded, runs or failed gets a status circle (`.tile-icon.success`, `.warning`, `.fail`).

### Chips, badges and status

- **A chip** (`.chip`) is a small pill with a neutral border. A status colours only its words (`.chip.failed`, `.chip.running`, `.chip.done`). `.chip.metric` is filled instead of outlined, for what a query measures; `.chip.quiet` has grey words, for a filter.
- **A count** (`.count`) is grey and adds its own parentheses: `Databases <span class="count">3</span>` reads "Databases (3)".
- **A status dot** (`.status-dot`, 8px) carries the colour of a state next to words that name it.
- **A tag** (`.tag`) is a grey label in Space Mono for an identifier, such as a table type.

### Alerts

An alert (`.alert`) draws attention to a message on the page, after [Home Assistant's alert](https://contributors.home-assistant.io/design/components/alert/). It never blocks: a decision before you can go on is a dialog, a short state next to something is a chip.

| Class | Colour | For |
|---|---|---|
| `.alert` | `--info`, sky blue | Context or a tip: read-only access, a limitation, what a page shows |
| `.alert.warning` | `--warning` | Something that needs attention or could go wrong |
| `.alert.error` | `--fail` | What went wrong and what to do about it; also a consequence that can't be undone, such as a secret shown once |
| `.alert.success` | `--success` | Something worked as intended |

- **The type's colour tints the box at 12%** and colours the 24px icon (`info`, `alert`, a check). The words keep `--text-primary`, so they read the same in every type.
- **A title is optional** (`.alert-title`, 500, `--text-display`) and sits above the message. Use it with a message, never alone: "Read-only access", then what it means.
- **An action is optional** (`.alert-action`, a link or a button) and sits on the right. When there is no room it moves below the message, still on the right.
- **Say what, and what to do.** "The data provider is unavailable. Start the stack and refresh the page.", not "Error".
- No border, no coloured left bar, and never more than one alert of the same type in a row.

```html
<div class="alert" role="note">
  <svg>…info…</svg>
  <div><strong class="alert-title">Read-only access</strong>Manage your team's databases and data shares in Workspaces.</div>
  <a class="alert-action" href="…">Open Workspaces ↗</a>
</div>
```

An error alert has `role="alert"` so a screen reader reads it when it appears; the others are `role="note"` or `role="status"`.

### Forms

- Labels above the field, in sentence case (`.field`). Fields are filled (`--surface-raised`) with a bottom line that turns blue and thicker on focus.
- Help text below in `--text-secondary`; an error below in `--fail` (`.field-error`), and `aria-invalid` on the field. See [Form validation](form-validation.md).
- Search and filters use an outlined pill (`.search-field`).
- A setting that is on or off is a switch (`.switch`, a `button` with `role="switch"` and `aria-checked`), not a checkbox.
- A value on a scale, such as Machine Learning's cut-off, is a slider drawn by the app, not the browser: a 4px `--border-visible` track, `--action` up to the value and a round `--action` thumb, like a switch that is on. The browser's own track is near white in dark.

### Tables

Sentence-case headings in `--text-secondary`, hairline rows, numbers aligned right with tabular figures. A wide table scrolls inside `.table-scroll`, never the page.

### Dialogs

24px corners, the title top left, the explanation in plain words below, *Cancel* then the action bottom right. A dialog asks before anything that touches production or can't be undone.

### Progress and loading

- **A running job is a segmented bar** (`.progress-segments`), one segment per step, with the step in words and the time beside it.
- **Loading is a thin bar with words** (`.loading`): "Loading the finding…". Never a spinner, a skeleton or text in brackets.
- **An empty state** (`.empty-state`) says what is missing and what to do next, with a heading in sentence case.

## Charts

A chart is a card (`.chart-card`) with a title (`.chart-title`), its unit and source in grey (`.chart-subtitle`, such as "MW · grid_capacity"), a legend from two series (`.chart-legend`), and **Show the data**: a table with the same numbers. Every chart also has a label that names what it shows. A note under the chart says only what holds for the view on screen, such as how many rows a sample shows.

### Categorical

Six colours in a fixed order, then grey for *Other*. Validated against `--surface` in both themes: neighbouring colours stay apart for the common kinds of colour vision deficiency, and every colour reaches 3:1 against the card.

| Order | Dark | Light |
|---|---|---|
| 1 Blue | <span class="swatch" style="background:#2a96e0"></span> `#2a96e0` | <span class="swatch" style="background:#1a86d0"></span> `#1a86d0` |
| 2 Orange | <span class="swatch" style="background:#f07422"></span> `#f07422` | <span class="swatch" style="background:#e8650a"></span> `#e8650a` |
| 3 Magenta | <span class="swatch" style="background:#e45cb0"></span> `#e45cb0` | <span class="swatch" style="background:#d6409f"></span> `#d6409f` |
| 4 Green | <span class="swatch" style="background:#3fb156"></span> `#3fb156` | <span class="swatch" style="background:#2f9e44"></span> `#2f9e44` |
| 5 Violet | <span class="swatch" style="background:#9b80f5"></span> `#9b80f5` | <span class="swatch" style="background:#7c5ce6"></span> `#7c5ce6` |
| 6 Teal | <span class="swatch" style="background:#14b3a0"></span> `#14b3a0` | <span class="swatch" style="background:#00a693"></span> `#00a693` |
| Other | <span class="swatch" style="background:#7a7a7a"></span> `#7a7a7a` | <span class="swatch" style="background:#8a8a8a"></span> `#8a8a8a` |

The tokens are `--series-1` to `--series-6` and `--series-other`.

- **Always in this order.** The first series is blue, the second orange, whatever the data. A series keeps its colour when you filter.
- **At most six series.** Group the rest as *Other*. A scatter plot uses at most three, because only the first three stay apart in every pair.
- **One series is blue.** Don't colour bars of one series by category; the axis already names them.
- **Status colours only for a judged value**, such as a gauge or a passed/failed bar. Never as a series colour.

### Sequential and diverging

- **Sequential** (`--sequential-1` to `--sequential-8`): one blue ramp from the surface to ink, for a heatmap or a value per cell. Light runs `#e8f2fb` to `#0c4474`; dark runs `#10202c` to `#bfdcf3`.
- **Diverging** (`--diverging-low`, `--diverging-mid`, `--diverging-high`): orange below the midpoint, grey at it, blue above, for a change or a residual.

### Lines, axes and marks

- Grid lines `--grid`, axis lines and ticks `--axis`, tick labels `--text-secondary` at 12px.
- Lines 2px and straight from point to point: a smoothed line invents values between them. Points only on hover or for fewer than a dozen values. Bars at most 48px wide, with 4px top corners and a 2px gap between bars of a group.
- A range band is the series colour at 15% opacity.
- A legend swatch shows the mark: a square for a bar, a short line for a line or area, a dot for a point, a dash for a reference line such as *Perfect match* (`.swatch`, `.swatch.line`, `.swatch.point`, `.swatch.reference`).
- Chart.js takes its colours from the tokens through `theme.ts` in Conversational BI and Machine Learning, and charts the agents generate get the same palette through their instructions.

## Writing

- **Sentence case** everywhere: headings, buttons, labels, menu items, table headings. Product names keep their capitals (dbt, Apache Iceberg, Keycloak).
- **Plain words**, from the person's side: "You can't change this team, you are a member" rather than "403 FORBIDDEN".
- **No capitals for emphasis, no text in brackets**, no eyebrows in a monospaced font. An eyebrow, where one helps, is a short phrase in grey sentence case.
- **Counts in parentheses**: "Databases (3)".
- **Identifiers as written.** A model, table or column name keeps its own case, even at the start of a line: `grid_capacity`, never "Grid_capacity". Sentence case is for our words, not for names.
- **Loading in words with an ellipsis**: "Loading…".
- **Name the environment in a confirmation**: "Turn on dbt in Production?".

## Accessibility

- Every interactive element is at least 44px high and shows a 2px `--focus` ring when focused from the keyboard.
- Text reaches 4.5:1, large text and chart marks 3:1, in both themes.
- Colour never carries meaning alone: a status always has words, a chart always has a table.
- Motion is short (150ms) and turned off under `prefers-reduced-motion`.

## Chat screens

Conversational BI and Machine Learning share one layout:

- **The chat keeps the full height and width.** What the conversation is about, such as the plan with its training run or the selected model with its guide, sits in the column left of the chat (300px, 260px below 1100px wide). Never put it above or beside the messages.
- **New conversation** sits at the top of that column. The page heading shows only before the first question.
- **Your messages are ink**: `--text-display` behind `--surface` text, aligned right. The answer has no bubble; it is text, a chart card or a table on the page.
- **Suggested questions are chips** under the answer.
- **The send button is the tonal primary button**, the one action of the chat screen. CopilotKit's own button colours are mapped to the `--action-quiet` tokens.
- **On a phone** the column stacks above the chat, with its details folded.

## Where the code lives

| What | Where |
|---|---|
| The design system | `contracts/design-system/v1/design-system.css`, copied unchanged to `public/`, each extension's `public/` and the React apps' `web/src/` |
| Header menus and Settings | `contracts/bridge/v1/{account-menu,apps-menu,settings}/` |
| Chart palette for Chart.js | `extensions/conversationalbi/web/src/theme.ts`, `extensions/ml/web/src/theme.ts` |
| Documentation theme | `docs/stylesheets/extra.css` |

Change a contract file there, then copy it to every app. `test/test_bridge.py` fails when a copy differs or when a page loads its own stylesheet before the design system.
