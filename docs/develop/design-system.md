# Design system

Both portals and every extension use the [Nothing design system](https://github.com/dominikmartn/nothing-design-skill). Read it first: monochrome, type does the work, spacing before dividers before borders, no shadows, one break in the pattern per screen. This page lists only what the platform decides on top of it, so every screen looks like the same product.

## Why this design

- **It fits what the platform is.** A data platform is technical work: tables, runs, numbers and logs. Nothing's industrial, instrument-panel style shows exactly that. Monochrome type and data carry the screen, and colour appears only when a value needs attention.
- **It shows that a UI built with AI doesn't have to look like every other one.** Much of this front-end was written with AI agents. Left to their defaults, agents produce the same look everywhere: blue buttons, soft gradients, cards with coloured left bars, a badge for everything. Giving the agent a design system as a skill, and holding every screen to it, gives a recognisable product of its own instead.
- **Pick your own when you build something else.** A design system skill works with any agent that can read one. For inspiration, see the [design system skills in Open Design](https://github.com/nexu-io/open-design/tree/main/plugins/_official/design-systems), more than a hundred styles from brutalist to editorial. Within this platform, stay with Nothing, so every screen still looks like one product.

## Tokens and fonts

- **The tokens live in each app's stylesheet**, with the same names and values: `public/style.css`, `user_portal/public/style.css`, every extension's `style.css` or `styles.css`. Don't add a colour outside them, and don't hard-code a token's value.
- **Dark is the default.** Light is the theme switch in the account menu, stored per browser as `iceberg-theme`. Both get the same care. Light mode is neutral grey (`--black: #f5f5f5`, `--surface: #fff`), not Nothing's warm off-white. The saved theme is applied before the first paint (`account-menu.js` loads without `defer`), so a light page never flashes dark.
- **Status colours**, the same in every app:

  | Token | Dark | Light | For |
  |---|---|---|---|
  | `--accent` | `#d71921` | `#d71921` | Marks: a dot, a border, a bar, a destructive button's outline |
  | `--fail` | `#ff5c63` | `#b8141b` | Red text: an error, a failed status, a destructive button's label |
  | `--warning` | `#d4a843` | `#7d6000` | Amber text: running, queued, attention |
  | `--success` | `#4a9e5c` | `#2a7340` | Green text: done, passed, healthy |

  Each text colour reaches 4.5:1 on every surface of its theme; the accent red does not on black, so text uses `--fail`. There is no blue and no info colour: information is grey.
- **Help text and hints** use `--text-secondary`. `--text-disabled` is only for what is disabled, and for timestamps.
- **Fonts are served by the app itself**, from `/fonts/` (Space Grotesk, Space Mono, Doto), never from Google Fonts: the Content Security Policy blocks outside hosts.
- **Doto** is only for the page heading (`h1`, 2.25rem) and the sign-in page. One word of a page heading may be red (`h1 > span`): that is the screen's one break.

## Colour on the value, never on the box

Nothing puts status colour on the value itself. The platform applies that strictly:

- **A status chip** (`.chip.failed`, `.chip.running`, `.producer-quality.warn`) keeps the neutral `--border-visible` border. Only its text takes the status colour.
- **No coloured boxes.** A card, tile, finding or notice gets no coloured border, left bar or background for its severity or state. Say the severity in words or with a coloured value inside.
- **What may carry a status colour:** the value's text, a status dot of 6–8px (`.status`, `.fv-dot`, `.dot`), the segments of a segmented progress bar and the fill of a gauge.
- **Red is an interrupt.** A red border or a 2px red left bar is only for an error (`.notice-error`, `.query-error`, `.gen-card.problem`, an invalid field) or a consequence that can't be undone (deleting a database, a secret shown once, a share that no longer grants what it says). A destructive button is red too.
- **A note is not an interrupt.** A read-only notice or a limitation gets a grey bar (`--text-secondary`), not a red one. A beta label is a grey pill.

## Charts

- **Monochrome.** Series are told apart by brightness and pattern, never by hue: the main series in `--text-display`, the next solid in a lighter grey, then dashed and dotted lines. Every series reaches 3:1 against the card in both themes, so a grey alone stops after about three steps: further bars and parts of one whole (a train/test split, the classes of a target) repeat those greys hatched, with a hairline outline. A range band is the one fill below 3:1 (10–15% opacity); its edges are the series around it.
- **Every chart has a text alternative:** a label that names what the active view shows, and a **Show the data** table.
- **Chart.js gets its colours from the theme** (`extensions/ml/web/src/theme.ts`, `Charts.tsx`), and the charts the agents generate get the same palette from the page (`openGenUI.ts`), with the rule spelled out in their instructions.
- Status colours appear in a chart only when the value is judged good or bad, for example a gauge's fill.

## Components

- **One filled button per screen**, for the action that moves the work forward (`.button.primary`, *Approve and train*). Everything else is a ghost button (`button.ghost`: no border, `--text-secondary`). Labels are plain verbs in sentence case.
- **Labels and eyebrows** are Space Mono in capitals (`.eyebrow`). Status text in the flow is in brackets, `[ LOADING THE FINDING ]`, never a skeleton or a spinner, and a count in parentheses, `(3)`. The active navigation item is in brackets too.
- **Touch targets are 44px high at least.** Cards have a radius of 16px at most; buttons are pills.
- **The header, the account menu, the apps menu and the settings page** come from [`contracts/bridge/v1/`](https://github.com/sanderdw/iceberg-data-platform/tree/main/contracts/bridge/v1). Copy their CSS into the extension unchanged; change it in the contract, then in every copy.

## Chat screens

Conversational BI and Machine Learning share one layout:

- **The chat keeps the full height and width.** What the conversation is about, such as the plan with its training run or the selected model with its guide, sits in the column left of the chat (300px, 260px below 1100px wide). Never put it above or beside the messages.
- **New conversation** sits at the top of that column. The page heading shows only before the first question.
- **A running job is a segmented progress bar**, one segment per step, with the step in words and the time beside it. The steps and the log open on request.
- **On a phone** the column stacks above the chat, with its details folded.
