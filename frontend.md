# DataLift Frontend Specification

**Version:** 1.0 (design spec) · **Stack:** Next.js (App Router) + React + TypeScript
**Companion docs:** `backend.md` (API, events, states), `database.md` (schema)

---

## 1. Purpose and experience goals

The frontend lets a person **describe a dataset, review the plan, approve spend, watch generation, judge image quality, and export**, with as little friction as possible.

Who uses it: ML engineers and data teams who judge images all day. Their primary jobs, in order:
1. **Decide** whether a plan is worth paying for (Plan screen).
2. **Judge** image quality quickly (Explorer, Review queue).
3. **Trust** the numbers (Report, check details, provenance).

### Experience principles

| # | Principle | In practice |
|---|---|---|
| E1 | **The images are the interface** | Image grids and viewers get the most space and a neutral surround; chrome recedes. |
| E2 | **No surprises before spend** | Cost, time, risk, and expiry are visible on the same screen as the Approve button. |
| E3 | **Show the evidence** | Every accept/reject shows which checks passed or failed, with measured value vs. threshold. |
| E4 | **Honest progress** | Progress is only shown when it comes from the server. No fake loading steps. |
| E5 | **Fast for experts** | Keyboard everywhere (review, navigation, command palette); bulk actions; URL-shareable filters. |
| E6 | **Calm under load** | Live updates are batched and throttled; the UI never flickers or reorders under the cursor. |
| E7 | **Recoverable** | Undo for decisions; confirm only for irreversible actions; drafts survive reloads. |

---

## 2. Technology stack

Pin exact versions in `package.json` and the lockfile; this lists **choices**.

| Concern | Choice |
|---|---|
| Framework | **Next.js, App Router**, current stable release |
| UI library | React (current stable), **TypeScript strict** |
| Styling | **Tailwind CSS** with CSS variables for design tokens (§3) |
| Components | **shadcn/ui on Radix primitives** (copied into the repo and restyled; not used with default look) |
| Server state | **TanStack Query** (with Next.js hydration for server-rendered first paint) |
| Client state | **Zustand** (UI-only state: selection, panels, shortcuts) |
| Forms / validation | **React Hook Form + Zod** |
| API client | **openapi-typescript + openapi-fetch**, generated from the backend OpenAPI schema |
| Tables / lists | **TanStack Table**, **TanStack Virtual** (virtualized image grids) |
| URL state | `nuqs` (type-safe search params for filters, sort, selected image) |
| Charts | **Recharts** for standard charts; custom SVG for funnel and coverage matrix |
| Motion | **Motion** (Framer Motion successor) used sparingly; CSS transitions for micro-interactions |
| Icons | **Lucide** |
| Dates / numbers | `Intl` APIs (no heavy date library) |
| Real-time | Native **EventSource** (SSE) with a reconnecting wrapper |
| Errors / telemetry | Sentry (errors), Web Vitals reporting, privacy-minded product analytics (opt-in) |
| Testing | Vitest + React Testing Library, **MSW** (API mocks), **Playwright** (E2E), **Storybook**, axe-core |
| Quality gates | ESLint (+ jsx-a11y), Prettier, `tsc --noEmit`, Lighthouse CI budgets |
| Package manager | pnpm |

---

## 3. Design direction

### 3.1 Concept: "the light table"
Photographers and editors judge images on a **light table**: a flat, neutral surface where the pictures are the only color. DataLift's interface follows that idea. The canvas is a cool neutral gray, images sit in crisp, square-cornered frames, and a **single accent color is reserved for decisions** (approve, continue, primary actions). Everything else is quiet.

This brief was checked against common generated-UI defaults and revised:
- Rejected a warm cream + serif + terracotta look (reads as a template, and clashes with image color judgment).
- Rejected near-black + neon accent (unsuited to long image-review sessions; tints color perception).
- Rejected a uniform card grid with one radius and one shadow everywhere (hierarchy is expressed by structure and tone instead; see radii in §3.4).
- Chose **neutral gray surrounds** in both themes because neutral backgrounds keep image colors judgeable.

### 3.2 Color tokens (starting values; verify contrast)

**Light theme ("Light table")**

| Token | Name | Value | Use |
|---|---|---|---|
| `--surface-canvas` | Table | `#E8EAEE` | App background |
| `--surface-frame` | Frame | `#FFFFFF` | Panels, image frames, dialogs |
| `--text-primary` | Ink | `#20242B` | Text |
| `--text-secondary` | Graphite | `#596070` | Secondary text |
| `--line` | Hairline | `#CDD1D8` | Dividers, outlines |
| `--accent` | Ultramarine | `#2B3FD6` | Primary actions, focus ring, "needs you" states |

**Semantic (state, always paired with icon + text)**

| Token | Light | Use |
|---|---|---|
| `--accept` | `#17724A` | Accepted, pass |
| `--reject` | `#B3363A` | Rejected, fail |
| `--review` | `#94620F` | Review, warning |
| `--info` | `#2B3FD6` | Needs your action |

**Dark theme ("Viewing booth")**: mid-gray, not black.

| Token | Value |
|---|---|
| `--surface-canvas` | `#2A2D32` |
| `--surface-frame` | `#34383E` |
| `--text-primary` | `#E9EBEF` |
| `--text-secondary` | `#A9AFBA` |
| `--line` | `#474C55` |
| `--accent` | `#93A3FF` |
| `--accept` / `--reject` / `--review` | `#5CC795` / `#F08A8D` / `#E0B35A` |

Rules:
- All text/background pairs must meet **WCAG 2.2 AA** (4.5:1 body, 3:1 large text and UI boundaries). The hex values above are starting points; a contrast check in CI (token test) must pass before release.
- Theme follows system preference, with a manual toggle (stored in a cookie so SSR renders the correct theme without flash).
- Image areas always use `--surface-canvas` (never pure white/black) so photos are judged against a neutral field.

### 3.3 Typography

| Role | Typeface | Notes |
|---|---|---|
| Display, page titles, big numbers | **Bricolage Grotesque** | Expressive grotesque; weight 600–700; use its optical-size axis at large sizes |
| UI and body | **IBM Plex Sans** | Weights 400/500/600; tabular figures on for all numerals (`font-variant-numeric: tabular-nums`) |

Both loaded with `next/font` (self-hosted, `display: swap`, subset). Fallback stack: `system-ui, sans-serif`.

Scale (rem on a 16 px base): `0.75 / 0.8125 / 0.875 / 1 / 1.25 / 1.5 / 2 / 2.75`. Body line-height 1.5; headings 1.15. Prose measure ≤ 68 characters. Sentence case everywhere. No all-caps labels; no tracked-out eyebrow labels. Counts, scores, and costs use tabular numerals in the UI face, not a monospace face.

### 3.4 Shape, space, and depth

| Token | Value | Applied to |
|---|---|---|
| Space unit | 4 px; scale 4/8/12/16/24/32/48/64 | Layout |
| `--radius-frame` | 2 px | **Image frames and thumbnails** (crisp, photographic) |
| `--radius-control` | 6 px | Buttons, inputs, chips |
| `--radius-panel` | 10 px | Panels, dialogs, popovers |
| Depth | Hairline + tone for static surfaces; shadow **only** on floating layers (popover, dialog, command palette) | Avoids the uniform soft-shadow look |

### 3.5 Motion
- Durations: 120 ms (micro), 200 ms (state change), 320 ms (panel). Easing: `cubic-bezier(0.2, 0.8, 0.2, 1)`.
- **One orchestrated moment**: when a plan arrives, the stage cards "develop" like a print: from slightly blurred and desaturated to sharp over ~600 ms, once per plan version. Nothing else animates on page load.
- Motion otherwise responds to a user action (expanding, confirming, moving a slider) and shows what changed.
- `prefers-reduced-motion`: the develop effect becomes an instant render; transitions drop to opacity only.

### 3.6 Voice and copy
- Plain, active, sentence case. Buttons say exactly what happens. The same action keeps the same name through the flow.
- Errors say what happened and what to do; they do not apologize.
- Empty states invite the next action.

**Vocabulary (fixed):**

| Action | Button | Confirmation toast |
|---|---|---|
| Approve plan | **Approve plan** | Plan approved |
| Preview | **Preview samples** | Preview started |
| Continue after pause | **Continue** | Run continued |
| Raise budget | **Raise cap** | Cap raised to {n} credits |
| Stop with current results | **Stop and keep results** | Run stopped; results kept |
| Cancel | **Cancel run** | Run cancelled |
| Export | **Create export** | Export ready |
| Follow-up | **Generate more** | Follow-up plan started |

**Job state labels (§ `backend.md` §6.1):**

| State | Label | Group |
|---|---|---|
| `draft` | Draft | neutral |
| `planning` | Planning | progress |
| `needs_input` | Needs your answers | **needs you** |
| `plan_ready` | Plan ready for approval | **needs you** |
| `preview_running` | Making preview samples | progress |
| `preview_ready` | Preview ready | **needs you** |
| `queued` | Waiting to start | progress |
| `running` | Generating | progress |
| `awaiting_checkpoint` | Paused for your approval | **needs you** |
| `paused_budget` | Paused at budget cap | **needs you** |
| `finalizing` | Finishing up | progress |
| `completed` | Complete | success |
| `failed` | Failed | danger (**needs you**: retry) |
| `cancelled` | Cancelled | muted |
| `expired` | Plan expired | muted |

"Needs you" states drive the dashboard's attention list and notifications.

---

## 4. Information architecture and routes

```
/login  /register  /forgot  /reset  /verify-email  /invite/[token]

/                         → redirects to last workspace
/w/[slug]                         Dashboard
/w/[slug]/projects                Projects list
/w/[slug]/projects/[pid]          Project overview (jobs, assets)
/w/[slug]/projects/[pid]/new      Composer (new dataset request)
/w/[slug]/jobs/[jid]              Job shell (header + stepper), default tab by state
    /plan                         Plan review
    /preview                      Preview samples
    /run                          Run monitor
    /images                       Explorer (grid; ?view=items for item view)
    /images/[imageId]             Image detail (drawer route, shareable)
    /review                       Review queue (focus mode)
    /report                       Quality report + gaps
    /export                       Exports
/w/[slug]/settings/(general|members|api-keys|webhooks|adapters|usage)
```

Default tab by job state: `planning`, `needs_input`, `plan_ready` → **plan**; `preview_*` → **preview**; `queued` … `finalizing` → **run**; `completed` → **report**; `failed` → **run**.

Route groups: `(auth)` (no shell) and `(app)` (shell with left rail and top bar). Parallel/intercepting routes are used for the image detail drawer so that it opens over the grid but is also a standalone URL.

---

## 5. App shell and global components

**Shell**
```
┌──────┬───────────────────────────────────────────────────────────┐
│ Rail │ Top bar: workspace switcher · project switcher · ⌘K ·     │
│      │          credits · notifications · account                │
│ Home │───────────────────────────────────────────────────────────│
│ Proj │                                                           │
│ Rev. │                      Page content                          │
│ Set. │                                                           │
└──────┴───────────────────────────────────────────────────────────┘
```
- Left rail: icons + labels, collapsible; keyboard navigable.
- Credits chip in the top bar: balance and held amount; click opens usage.
- **Command palette (⌘/Ctrl+K)**: jump to project/job, "New dataset", "Go to review", theme toggle, shortcuts help. Fuzzy search across projects and jobs.
- **Notifications panel**: items from the "needs you" states (plan ready, checkpoint, budget pause, export ready), each linking to the right tab. Unread dot on the bell.
- **Toasts**: confirm actions using the vocabulary above; errors persist until dismissed.
- **Shortcuts help** (`?`): context-aware list.
- **Offline/connection banner**: shown when the SSE stream or network is down ("Live updates paused. Reconnecting…").

---

## 6. Screen specifications

### 6.1 Dashboard (`/w/[slug]`)

Purpose: show what needs the user right now, and what is running.

```
┌ Needs you (3) ────────────────────────────────────────────────┐
│ Car damage v2     Plan ready for approval      expires in 2 d │
│ Warehouse boxes   Paused for your approval     stage 1 done   │
│ Gym equipment     Paused at budget cap         812 / 800      │
├ Running ──────────────────┬ Recent ───────────────────────────┤
│ live mini-progress rows   │ completed jobs with thumbnails    │
└───────────────────────────┴───────────────────────────────────┘
 [ New dataset ]
```
- Data: `GET /workspaces/{wid}/jobs?state=…` (attention set, running set, recent).
- Empty state: "No datasets yet. Describe what you need and attach a few reference photos." with a primary **New dataset** button and three clickable example prompts.

### 6.2 Composer (`/projects/[pid]/new`)

Purpose: capture the request with minimum effort; the planner does the structuring.

```
┌ Describe the dataset ─────────────────────────────────────────┐
│ [ large textarea, placeholder example ]                       │
│  Try: "Add a dent, a crack and dust to four sides of 400 cars"│
├ Reference images ─────────────────────────────────────────────┤
│ [ drop zone ]  thumbs with status (uploading, ready, flagged) │
├ Options (collapsed by default) ───────────────────────────────┤
│ Target count · Label type · Quality level · Budget cap        │
└───────────────────────────────────────────────────────────────┘
                                         [ Create plan ]
```
Behavior:
- Prompt first. Structured fields are optional overrides; the planner fills the rest and shows its interpretation on the Plan screen.
- Uploads: multi-file drag-drop; client-side checks (type JPEG/PNG/WebP, ≤ 25 MB, ≤ 8,000 px); direct-to-storage upload via presigned URLs with per-file progress; `complete` call; server validation result appears per thumbnail (e.g., "Faces detected. Confirm you have the right to use this photo").
- If any asset has `privacy_flags`, a required checkbox appears: "I have the rights to use these images."
- Existing project assets can be picked from a library tab.
- Draft (prompt + selected asset ids + options) is saved to local storage per project so a reload does not lose work.
- **Create plan** validates the prompt and permits zero references for new image creation (December 3 recovery plan). Selected references require rights confirmation; edits and source-dependent variation still require real source inputs. On submit: `POST /projects/{pid}/jobs` → navigate to `/jobs/{jid}/plan`.
- Validation errors are inline and specific ("Reference images must be JPEG, PNG, or WebP").

### 6.3 Plan review (`/jobs/[jid]/plan`): the hero screen

Purpose: let the user **understand, adjust, and approve** the plan before any expensive work.

**While planning**: skeleton layout with elapsed time ("Planning… 12 s"). No simulated steps. If it takes longer than expected (> 60 s), show a notice and keep waiting; on failure show the error code with **Try again**.

**If the planner needs answers** (`needs_input`): blocking questions appear at the top as a single focused panel with the default preselected; **Continue planning** submits answers.

**When ready:**

```
┌ Header: Car damage v2 · Plan ready for approval ─ stepper ───────────────┐
│ Plan 2  [v1 ▾ compare]        Estimates expire in 2 days 4 hours         │
├──────────────────────────────────────┬───────────────────────────────────┤
│ What we understood                   │ Will it work?                     │
│  400 cars × 4 views = 1,600 images   │  ◐ Partial fit                    │
│  Labels: boxes   Quality: balanced   │  − Dents are the hardest to       │
│  [dent] [crack] [scratch] [dust]     │    render believably              │
│  (editable chips)                    │  + Cars are well covered by       │
│                                      │    detectors and segmenters       │
│ Stages                               │                                   │
│  1 ─────────── 2 ───────── 3         │ Cost and time                     │
│  [Edit: add damage]  [..]   [..]     │  Credits   900 – 1,800            │
│   adapter ▾  count ▾  pause after ☐  │  Time      1 – 3 hours            │
│   gate: min 35% accepted             │  Accepted  ~1,000 – 1,300 images  │
│                                      │  Confidence: low (no history yet) │
│ Assumptions (1)                      │                                   │
│                                      │ Risks (2)  Questions (1)          │
├──────────────────────────────────────┴───────────────────────────────────┤
│ Budget cap [ 2,250 ] credits   [Approve plan]  [Preview samples]         │
│                                [Revise plan…]  [Discard]                 │
└───────────────────────────────────────────────────────────────────────────┘
```

Details:
- **Understanding** is editable inline (counts, classes, label type, quality level, views). Edits mark the plan as "modified" and the primary action becomes **Update plan** (calls revise with a patch and returns a new version) until the new version is ready.
- **Stages** render as a connected sequence (numbered, because the order matters). Each card: type icon, name, adapter selector (only enabled adapters), target count, "pause after this stage" toggle, gate summary, and a plain-language description of what it does. Expand for parameters.
- **Will it work?**: rating (`good`, `partial`, `poor`) as icon + word + score; reasons listed with positive/negative markers. For `poor`, approval requires ticking "I understand this may produce low-quality data."
- **Cost and time**: ranges drawn as a range bar (low to high), never a single number. Confidence label with tooltip: "Based on default estimates" or "Based on N earlier runs."
- **Risks** and **Questions**: risks list with mitigation text; questions answered inline (non-blocking show defaults). Blocking questions disable **Approve plan** with an explanatory tooltip.
- **Budget cap**: prefilled with the suggested cap (≈ 1.25 × high estimate); editable; shows available credits; if insufficient: inline error with link to usage (`402 insufficient_credits` is also handled).
- **Revise plan…**: opens a side panel with a text box ("make dents more subtle and add overcast lighting") and quick suggestions. Result: a new version appears with a **diff** highlighting changed fields (from `diff_from_prev`).
- **Version compare**: dropdown lists versions; selecting one shows a read-only snapshot with a diff toggle.
- **Expiry**: countdown banner; at expiry the page shows "This plan expired. Estimates may be out of date." with **Clone job**.
- **Approve plan** calls `POST …/plans/{version}/approve` with the cap; the button shows a pending state and the page waits for the server state (no optimistic transition). On success: navigate to the Run tab. `409 stale_plan` shows "A newer plan version exists" with a button to load it.
- Keyboard: `⌘/Ctrl+Enter` approves when enabled.

### 6.4 Preview (`/jobs/[jid]/preview`)

Purpose: catch quality problems for a few samples before the full run.

```
┌ Preview: 5 samples · cost 38 credits · 3 would be accepted ───────────┐
│ ┌────────┐ ┌────────┐ ┌────────┐ ┌────────┐ ┌────────┐               │
│ │ sample │ │ sample │ │ sample │ │ sample │ │ sample │  (frames)      │
│ └────────┘ └────────┘ └────────┘ └────────┘ └────────┘               │
│ ✓ accepted  ✓ accepted  ⚠ review  ✕ rejected  ✓ accepted             │
├ Selected sample ─────────────────────────────────────────────────────┤
│ [ before ◀━━●━━▶ after slider ]    Checks: V04 pass · V05 pass ·      │
│                                    V06 fail (crop doesn't look like   │
│                                    a dent: 0.31)                      │
└───────────────────────────────────────────────────────────────────────┘
  [Approve full run]   [Revise plan]   [Discard]
```
- Edit stages show a **before/after slider** (parent image vs. result), keyboard operable (arrow keys), with a toggle to show the edit mask.
- Each sample lists check results in plain language with measured value vs. threshold.
- Multi-stage chains show each stage's result for the same item as a horizontal filmstrip.
- Summary line projects preview acceptance (with a caution that five samples are a rough signal).
- **Approve full run** → `POST /jobs/{jid}/preview/approve`.

### 6.5 Run monitor (`/jobs/[jid]/run`)

Purpose: confidence and control while work happens.

```
┌ Generating · Stage 2 of 3 ─────────────── Spend 412 / 2,250 credits ─┐
│ Stage 1 ✓ done ──── Stage 2 ● running ──── Stage 3 · waiting         │
│                                                                       │
│  Generated 640    Accepted 412    In review 38    Rejected 190        │
│  Accept rate 64% (sparkline)        ETA ~48 min                       │
│                                                                       │
│  Latest images  [thumb][thumb][thumb][thumb][thumb] …                 │
│  Top reasons for rejection: edit too weak (41) · duplicate (22) …     │
├───────────────────────────────────────────────────────────────────────┤
│ [Cancel run]                                       [Raise cap]        │
└───────────────────────────────────────────────────────────────────────┘
```
- Data: `GET /jobs/{jid}`, `/stages`, `/metrics`, plus SSE (§8). Counters animate with number transitions only when the change is meaningful; updates are batched at ≤ 2/s.
- **Latest images** is a throttled strip; hovering pauses the strip so the cursor never targets a moving item; clicking opens the detail drawer.
- **Checkpoint banner** (state `awaiting_checkpoint`): a prominent panel replaces controls: "Stage 1 finished. 412 of 400 target accepted. Review the results, then continue." Actions: **Continue**, **Stop and keep results**, **Cancel run**. If triggered by a failed gate: "Accept rate was 21%, below the 35% minimum. Continuing may waste credits." with the failing top reasons and a link to the Explorer pre-filtered to rejected images.
- **Budget pause** (state `paused_budget`): "Spend reached your cap of 800 credits." with a numeric input and **Raise cap**, plus **Stop and keep results**.
- **Failure** (state `failed`): error code and message, which stage, what was kept, and **Retry** (resumes from the failed stage; completed work is not repeated).
- `finalizing`: indeterminate state labelled "Finishing up: building report and index" (real state, not simulated progress).
- On `completed`: a confirmation panel with key numbers and primary **View report**.

### 6.6 Explorer (`/jobs/[jid]/images`)

Purpose: browse, filter, and judge any image in the job.

```
┌ Filters ──────────┬ Toolbar: [Grid | Items] sort ▾  1,238 images ──────┐
│ Status ☑ accepted │ ┌────┐┌────┐┌────┐┌────┐┌────┐┌────┐              │
│        ☐ rejected │ │    ││    ││    ││    ││    ││    │ virtualized  │
│ Class  ▾          │ └────┘└────┘└────┘└────┘└────┘└────┘              │
│ Stage  ▾          │  score badge + status icon on each frame           │
│ Score  ──●─────●─ │                                                    │
│ Failed check ▾    │                                                    │
│ View   ▾  Item    │ Selection bar: 12 selected [Accept][Reject][Flag]  │
└───────────────────┴─────────────────────────────────────────────────────┘
```
- **Virtualized grid** (TanStack Virtual), 256 px thumbnails, adjustable density (compact / comfortable / large).
- **Filters are URL state** (`nuqs`) so a filtered view can be shared; counts per facet come from `GET /jobs/{jid}/images/facets`.
- **Selection**: click, shift-click range, `⌘/Ctrl+A` page, and "Select all {N} matching filter" for bulk decisions (`images:bulk-decision` with a filter body). Bulk actions require a confirm dialog that states the number affected, with undo toast for 10 s.
- **Items view** (`?view=items`): one row per item showing its views side by side (e.g., a car's four sides) with per-view damage badges; clicking opens the item detail.
- **Image detail drawer** (route-intercepted, deep-linkable):
  - Large image on neutral surround; zoom/pan; overlays toggles: boxes, masks, edit mask, labels text.
  - **Before/after slider** against the parent image for edit/vary stages.
  - Tabs: **Checks** (each check: name, outcome icon+text, measured value vs threshold, short explanation), **Labels** (edit box/mask/class; saves a new label version), **Provenance** (chain: reference → stage 1 → stage 2, with adapter, version, seed, prompt, params), **History** (decisions with actor and time).
  - Actions: **Accept**, **Reject**, **Flag for review**; `←/→` navigate within the current filtered list; `Esc` closes.
- Thumbnails show status with icon + color, quality score as a number, and a small synthetic marker.

### 6.7 Review queue (`/jobs/[jid]/review`)

Purpose: fast, keyboard-first triage of items the system was unsure about.

```
┌ 12 of 48 open ─────────────── reason: detector disagreement ─────────┐
│                                                                      │
│               [ large image with overlays ]                          │
│                                                                      │
│ Primary box vs cross-check box overlap: 0.42 (needs 0.50)            │
├──────────────────────────────────────────────────────────────────────┤
│ [A] Accept   [R] Reject   [E] Edit label   [U] Undo   ←/→ move       │
└──────────────────────────────────────────────────────────────────────┘
```
- Focus mode: one image at a time, preloading the next 3.
- Shows the reason and the relevant check data. For `audit_sample` items **no system verdict is shown** (to avoid bias in audit estimates); the label reads "Routine quality sample."
- Keys: `A` accept, `R` reject, `E` edit label (inline box editor), `U` undo (re-applies the previous decision via `PATCH /images/{id}/decision` within a 10 s window), `←/→` or `J/K` previous/next, `?` help.
- Resolving calls `POST /review-items/{id}/resolve`; the UI advances immediately (optimistic) and rolls back with an error toast if the server rejects.
- Progress bar and a short completion state: "Queue clear. {n} images added to your dataset."
- Touch: large buttons; swipe gestures optional and never the only way.

### 6.8 Report (`/jobs/[jid]/report`)

Purpose: show whether the dataset is good, what is missing, and what to do next.

Sections:
1. **Summary**: accepted count vs. target, acceptance rate, spend, duration.
2. **Funnel**: generated → passed hard checks → accepted / review / rejected, per stage (custom SVG).
3. **Why images were rejected**: ranked bars of failed checks (click filters the Explorer).
4. **Class balance**: bar chart with target lines; imbalance flagged.
5. **Coverage matrix**: class × variation grid; cells show count vs. target; **empty and under-filled cells are highlighted** and clickable.
6. **Closeness to your references**: domain-gap readouts with tooltips ("Lower means the generated images look more like your reference photos") and a per-image distribution histogram.
7. **Diversity**: readout + near-duplicate rate.
8. **How much to trust this report**: audit estimates (verifier precision/recall with intervals) from sampled human review, and a note stating the scores are quality indicators, not a prediction of model accuracy.
9. **Gaps and next steps**: each recommendation ("No crack images under overcast lighting; suggest 80 more") with **Generate more** → `POST …/gaps/{gid}/spawn` → opens the new job's plan.

Primary action: **Create export**.

### 6.9 Export (`/jobs/[jid]/export`)

- Format picker (YOLO, COCO, image folders) with a one-line description each.
- Split configuration (train/val/test sliders, validated to sum to 100%), with the explanation "All views of one item stay in the same split."
- Option: include images still in review (off by default).
- **Create export** → status row with progress; when ready: **Download** (presigned URL), expiry date, size, image count, manifest link.
- Previous exports list with expiry; expired ones show "Expired. Create it again."

### 6.10 Settings
- **General**: workspace name, slug, default quality level, review enabled, "approval requires admin above N credits".
- **Members**: list, invite by email, role change, remove; role explanations.
- **API keys**: create (secret shown once with copy), scopes, last used, revoke.
- **Webhooks**: endpoints, events, test delivery, delivery log.
- **Adapters**: enabled adapters with capabilities and per-credit cost; configure non-secret settings; secrets are entered once and stored by reference.
- **Usage**: credit balance, holds, ledger table with filters and CSV download.

### 6.11 Auth screens
Login, register, forgot/reset, email verification, invite acceptance. OAuth buttons. Clear inline errors, password rules shown before failure. After login, return to the originally requested URL.

---

## 7. Data fetching and state

**Principles**
- Server state lives in **TanStack Query**; the server is the source of truth. UI-only state (selection, open panels) lives in Zustand or component state.
- First paint uses **server components** to fetch initial data with forwarded cookies and **hydrates** the query cache (`HydrationBoundary`). Interactive parts are client components.
- Query keys are structured: `['job', jid]`, `['job', jid, 'stages']`, `['images', jid, filters]`, `['plan', jid, version]`.
- Lists use **cursor pagination** with infinite queries; filters come from URL params.
- Mutations: approvals, state changes, and budget changes are **not optimistic** (wait for the server state). Review decisions and label edits are optimistic with rollback.
- All API types come from the generated client. A CI step regenerates types from the backend OpenAPI schema and fails on a breaking diff.

**Auth handling**
- Browser session via `HttpOnly; Secure; SameSite=Lax` cookies set by the backend. **No tokens in JavaScript or local storage.**
- API reached **same-origin**. In production, an ingress/reverse proxy routes `/api/v1/*` directly to the API service (preferred: no extra hop and no buffering of event streams). In development, Next.js `rewrites` proxy `/api/*`.
- Mutating requests send `X-CSRF-Token` read from a non-HttpOnly companion cookie.
- On `401`, a single-flight refresh runs once; if it fails, redirect to `/login?next=…`.
- `middleware.ts` only checks cookie presence for route protection (cheap); real authorization is the API's job.
- Role-aware UI: controls the user cannot use are hidden or disabled with an explanation, but the server is still authoritative.

**Presigned image URLs**
- Responses contain short-lived URLs. `<SignedImage>` handles load failure (expired URL) by refetching the resource and retrying once; skeleton shimmer while loading; `loading="lazy"`, `decoding="async"`, explicit width/height to prevent layout shift.

---

## 8. Real-time (SSE)

`useJobStream(jobId)`:
- Opens `EventSource('/api/v1/jobs/{id}/events')` while a job page is mounted and the job is non-terminal.
- Reconnect is automatic; `Last-Event-ID` resume is handled by the browser. After more than 3 failed reconnects, switch to polling `GET /jobs/{jid}` every 5 s and show the connection banner.
- Events update the query cache directly (`setQueryData`) for `job.state_changed`, `stage.progress`, `checkpoint.required`, `budget.*`; `image.created` events append to the live strip only (throttled), not to the Explorer list (to prevent reordering under the cursor). Explorer shows a "N new images. Refresh" pill instead.
- Progress events are batched through `requestAnimationFrame` and applied at most twice per second.
- `aria-live="polite"` announcements are limited to meaningful changes (stage started/finished, checkpoint, budget pause, completion), not every counter tick.
- Workspace-level stream (`/workspaces/{wid}/events`) feeds notifications and the dashboard's attention list.

---

## 9. Forms and validation

- Zod schemas mirror backend constraints (limits come from a `/config` endpoint response where possible, to avoid drift).
- Validation timing: on blur for fields, on submit for forms; async checks (slug availability) debounced.
- Server `problem+json` errors map to fields when `errors[]` is present, otherwise to a form-level alert with the `code`-specific message.
- Unsaved changes: prompt only for forms with meaningful input (composer, plan edits).
- File inputs: drag-drop, paste, and keyboard-accessible button; each file shows name, size, status, remove.

---

## 10. Accessibility (WCAG 2.2 AA)

- Fully keyboard-operable, including image grid (arrow keys move focus, Enter opens, Space selects), before/after slider (arrow keys), review queue (shortcuts), and command palette.
- **Visible focus**: 2 px ring in `--accent` with offset on all focusable elements; never removed.
- **Color is never the only signal**: statuses use icon + text + color.
- Semantic landmarks and heading order; skip link; dialogs trap focus and restore it.
- Image alt text: generated images get "Generated {class} image, item {id}, {view}"; overlays have text alternatives in the Checks and Labels tabs.
- Charts have data-table alternatives; the coverage matrix is a real table.
- Live regions limited and polite (see §8). Respect `prefers-reduced-motion` and `prefers-color-scheme`; support browser zoom to 200% without loss of function; target size ≥ 24×24 px (≥ 44 px on touch).
- Automated axe checks in CI plus a manual screen-reader pass on the six key flows before release.

---

## 11. Performance

Targets (to validate in CI with Lighthouse and RUM):

| Metric | Target |
|---|---|
| LCP (dashboard, plan) | ≤ 2.5 s at p75 |
| INP | ≤ 200 ms at p75 |
| CLS | ≤ 0.1 |
| Initial JS for the app shell | ≤ ~200 KB gzipped (route-level code splitting for charts, editors, command palette) |

Tactics:
- Server components for data-heavy first paint; Suspense streaming with skeletons shaped like the final layout.
- Virtualized grids; thumbnails at fixed sizes; prefetch next page and next review images.
- Heavy widgets (charts, label editor, before/after slider) dynamically imported.
- Debounced filter inputs; memoized selectors; avoid re-rendering the grid on SSE ticks.
- Self-hosted fonts with subsetting; `font-display: swap`.
- Cache headers for static assets; `stale-while-revalidate` for read-mostly queries.

---

## 12. States: loading, empty, error

| Situation | Treatment |
|---|---|
| Loading | Skeletons matching the final layout (no spinners for page content); spinners only inside buttons |
| Empty list | A sentence on what belongs here plus the primary action (e.g., "No images match these filters. Clear filters.") |
| No references yet | "Describe new images to create, or add optional references. Editing and source-based variations require an input image. Reference-domain comparison is not applicable without references." |
| API error | Inline panel: what happened, the error code, **Try again**; `request_id` available under "Details" for support |
| Not found / no access | Clear message and a link back to the workspace |
| Network lost | Banner; actions that need the network are disabled with explanation |
| Expired plan | "This plan expired. Estimates may be out of date." + **Clone job** |
| Insufficient credits | Inline on the Approve panel with the shortfall and a link to usage |
| Stale plan | "A newer plan version exists." + **Load latest** |
| Upload rejected | Per-file reason and what to change |

Error boundaries per route segment (`error.tsx`) so a failure in one panel does not blank the page.

---

## 13. Responsive behavior

| Breakpoint | Behavior |
|---|---|
| ≥ 1280 px | Full layout: rail + two-column plan screen + filter side panel in Explorer |
| 1024–1279 px | Rail collapses to icons; plan right column stacks under the stages |
| 640–1023 px | Filters move to a sheet; grids reduce columns; review queue works full-width |
| < 640 px | Priority tasks work: dashboard, job status, approve/continue/raise cap, notifications, review queue. Dense screens (explorer filters, label editor, report matrix) degrade gracefully (scrolling tables, read-only editor) |

Approvals and checkpoint decisions must be completable on a phone.

---

## 14. Frontend security

- No secrets in client code; only `NEXT_PUBLIC_*` values that are safe to expose.
- **Content Security Policy** (nonce-based scripts; `img-src` allows the storage host for presigned URLs; `connect-src` allows the API origin); `frame-ancestors 'none'`; `Referrer-Policy: strict-origin-when-cross-origin`; `X-Content-Type-Options: nosniff`.
- Planner/LLM-written text (summaries, risks, rationale) and user prompts are rendered as **plain text** or through a restricted markdown renderer (no raw HTML, links get `rel="noopener noreferrer"`).
- Webhook URL input validated client-side (https only); the server enforces SSRF protections.
- API key secrets are shown once, never stored in the client state beyond the dialog's lifetime.
- Clear sensitive state on logout (query cache, Zustand stores).

---

## 15. Analytics and telemetry

- Error tracking (Sentry) with PII scrubbing; **no image URLs or prompts** in telemetry payloads.
- Web Vitals reported to the backend metrics endpoint.
- Product analytics are **opt-in**, event-based and minimal: `plan_viewed`, `plan_approved`, `preview_requested`, `checkpoint_continued`, `review_session_completed`, `export_created`, `gap_spawned`. No content fields.
- Funnel metrics to watch: plan→approve rate, preview usage, time to approve, plan revisions per job, review throughput (images/min), checkpoint stop rate.

---

## 16. Testing strategy

| Level | What |
|---|---|
| Unit | Utilities, Zod schemas, state-label mapping, estimate range formatting, filter↔URL serialization |
| Component | Testing Library for plan cards, check list, slider (keyboard), selection logic, forms |
| Storybook | Every shared component in all states and both themes; visual regression snapshots; axe addon |
| Integration | MSW-backed page tests: plan screen with each feasibility rating; blocking questions; stale/expired plan; budget pause; failed job |
| E2E (Playwright) | Core flow: register → create project → upload references → create plan → revise → preview → approve → watch run → checkpoint continue → review → report → export. Run against a backend with fake adapters in CI (nightly full run, smoke on every PR) |
| SSE tests | Simulated stream with drops, duplicates, out-of-order events; fallback to polling |
| Accessibility | axe in CI on key routes; keyboard-only E2E for review queue and explorer |
| Performance | Lighthouse CI budgets; bundle-size checks per route |
| Visual | Contrast test over design tokens (fails the build when a token pair drops below AA) |
| Cross-browser | Current evergreen Chrome, Firefox, Safari, Edge; iOS Safari and Android Chrome for mobile flows |

---

## 17. Project structure

```
datalift-web/
  src/
    app/
      (auth)/login, register, forgot, reset, verify-email, invite/[token]
      (app)/
        layout.tsx                      # shell: rail, top bar, command palette
        w/[slug]/
          page.tsx                      # dashboard
          projects/…                    # list, overview, new (composer)
          jobs/[jid]/
            layout.tsx                  # job header + stepper
            plan/ preview/ run/ images/ review/ report/ export/
            @drawer/(.)images/[imageId] # intercepted image drawer
          settings/…
      api/                              # only thin route handlers if needed (e.g., theme cookie)
      global-error.tsx, not-found.tsx
    components/
      ui/                               # restyled shadcn primitives
      plan/ run/ explorer/ review/ report/ upload/ shell/
    features/                           # hooks + logic per domain (jobs, plans, images, review, exports)
    lib/
      api/                              # generated schema, client, error mapping
      sse/                              # EventSource wrapper, useJobStream
      query/                            # query client, keys, hydration helpers
      format/                           # numbers, ranges, durations, state labels
      shortcuts/                        # keyboard manager
    styles/                             # tokens.css, globals.css
    stories/ tests/ e2e/
  public/
  next.config.ts, tailwind.config.ts, middleware.ts
```

---

## 18. Configuration

| Variable | Scope | Purpose |
|---|---|---|
| `NEXT_PUBLIC_APP_URL` | client | Canonical app URL |
| `BACKEND_URL` | server only | API origin for server-side fetches and dev rewrites |
| `NEXT_PUBLIC_SENTRY_DSN` | client | Error reporting |
| `NEXT_PUBLIC_ANALYTICS_ENABLED` | client | Opt-in analytics switch |
| `NEXT_PUBLIC_STORAGE_HOST` | client | Allowed image host for CSP |

Feature flags (server-evaluated): `video_datasets`, `experimental_embedder`, `review_swipe`.

---

## 19. Definition of done (per screen)

1. Matches this spec, including empty/loading/error states and both themes.
2. Keyboard-complete; passes axe; screen-reader pass for primary flows.
3. Uses generated API types; no hand-written response types.
4. Handles `401`, `402`, `409`, `422`, `429`, and network failure paths.
5. Live updates throttled; no layout shift on update.
6. Storybook stories, unit/integration tests, and Playwright coverage for primary flows.
7. Performance budgets met on the route.
8. Copy follows the fixed vocabulary (§3.6).

---

## 20. Open decisions

1. **Final product name and brand mark**: tokens and typography are brand-agnostic until decided.
2. **Notification channels**: in-app only for v1; email digests later.
3. **Label editor depth**: v1 edits boxes and class; polygon/mask editing is a later addition.
4. **Mobile review gestures**: swipe is optional pending usability testing.
5. **Typeface licensing/availability** (Bricolage Grotesque, IBM Plex Sans): confirm self-hosting terms before launch.
