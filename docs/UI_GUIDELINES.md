# UI guidelines

This document is the source of truth for stable ClearSpend interaction patterns
and the review process for substantial interface changes.

## Design process

For a significant layout, navigation, chart, or editing-flow change:

1. Explain the proposed behavior and tradeoffs.
2. Create a separate review prototype when requested.
3. Use synthetic data in any tracked prototype.
4. Obtain approval before replacing the production interaction.
5. Back up relevant files and the database when the implementation can mutate
   persisted state.
6. Verify the production flow with real local data without copying that data
   into tracked assets.

Local review prototypes derived from real dashboard data must remain ignored.

## Vue implementation and state

- Author production UI in `frontend/src/`; `dist/` is generated build output.
- Give a feature component one primary workflow. Extract an editor, browser, or
  modal when it has independent loading, validation, saving, or focus behavior.
- Keep transient interaction and form state component-local. Use a feature
  composable for shared reactive behavior and server responses for persisted
  financial authority. Do not create competing browser caches or calculations.
- Use the centralized API client and domain contracts for all HTTP behavior.
- Avoid direct DOM manipulation of Vue-owned elements except a documented
  adapter such as focus management. Render text safely and do not introduce
  dynamic HTML without a reviewed sanitization boundary.
- Keep feature-specific CSS with the feature when practical. Global styles own
  application layout, shared tokens and intentionally common primitives.
- Dashboard changes require functional checks at desktop and narrow widths;
  visible changes require reviewed visual snapshots where the suite covers them.

## Selectable themes

- Use the semantic `--ui-*` contract instead of literal palette colors in
  shared components and feature presentation.
- Keep palette definitions free of feature selectors. A theme changes colors,
  not typography, spacing, dimensions, workflow behavior or financial data.
- Preserve status meaning and chart readability with labels or other non-color
  information, and review representative light and dark palettes.
- Follow [`DASHBOARD_THEMES.md`](DASHBOARD_THEMES.md) for supported identifiers,
  ownership, persistence and the theme-change checklist.

## Shared UI components

- Generic cross-feature primitives live under `frontend/src/shared/ui/` only
  after the maintained UI inventory demonstrates at least two independent uses.
- Shared components own native semantics, accessibility relationships and their
  visual contract. Features retain workflow state, validation, API calls and
  financial meaning.
- Use semantic variants and documented density tiers. Do not pass arbitrary
  feature colors, radii or layout rules into a shared primitive.
- Shared buttons use regular sizing for form and approval actions and compact
  sizing for contextual header or inline actions. Their primary, secondary,
  soft-accent, danger and ghost treatments derive from semantic theme tokens;
  features must not supply arbitrary button colors or dimensions.
- Shared dialogs use finite size tiers: compact for short forms, medium and wide
  for the two established transaction-editor layouts, standard for constrained
  detail lists, large for broad detail workflows, and browser for fixed-height
  transaction exploration. Analysis is the wider fixed-height tier for dense
  recurring/import data; insight is the constrained evidence/review tier; and
  management is the split list/editor workspace. Features must not pass
  arbitrary dialog dimensions.
- Inputs and selects use regular density by default. Dense is reserved for
  demonstrated compact management and table contexts; it must retain a visible
  label or explicit accessible name and native keyboard behavior.
- Shared components must not import feature modules. A feature-specific wrapper
  may compose shared primitives.
- Migrate one complete workflow slice at a time and remove only selectors whose
  known consumers migrated.
- Component contracts run through the ordinary `npm test` command. The
  development gallery uses synthetic data and is excluded from production.

## Data presentation

- Production UI values come from the local API; do not hardcode live values.
- Preserve both purchase date and reporting/billing information in detailed
  transaction views.
- Use the existing category-color system consistently in donut charts, stacked
  daily bars, legends, and tooltips.
- Tooltips must identify the represented category or metric rather than relying
  on color alone.
- Empty states and missing values must be explicit; do not display fabricated
  zeros or demo transactions.

## Dashboard loading

- Keep runtime health checking separate from dashboard data loading. After a
  successful health response, mount the dashboard and let its shared and
  independent requests resolve progressively.
- Initial loads and reporting-scope changes use structural skeletons. Never
  show financial values from an earlier period, month, card, category scope, or
  income-visibility state under a newly selected control.
- Associate each response with the parameters that produced it. Request IDs
  prevent late writes; matching response and selected scope identities decide
  whether data is safe to render.
- A same-scope refresh may retain matching content with a restrained updating
  state. A refresh failure retains that content and presents a retry action;
  an initial or scope-change failure presents a blocking error.
- Skeletons are decorative, expose no fabricated financial values, and use the
  shared `UiSkeleton` primitive with feature-owned dimensions and layout.
- Loading panels expose `aria-busy`. `App.vue` owns one polite dashboard loading
  announcement; individual panels must not create competing loading live
  regions.
- Skeleton animation uses semantic theme tokens and becomes static under
  `prefers-reduced-motion: reduce`. Do not impose a minimum display duration.

## Transactions

- On the first request after opening the transaction browser, keep its header
  and search control available and use structural table skeletons instead of a
  textual loading state. Later in-place requests retain the current table with
  a restrained updating indicator.
- Default individual transactions to purchase date descending.
- Column headers act as sort controls and expose the active sort direction.
- Category transaction views offer grouped and individual modes.
- Collapsed rows summarize one display identity and category.
- Expanded rows show all available transaction fields, not a reduced four-field
  subset.
- Preserve original merchant descriptions inside expanded/individual details.
- Use a compact edit affordance, such as the approved edit icon on hover/focus,
  instead of repeating a large action beneath every category.
- In the all-transactions table, reimbursement editing uses a compact icon-only
  action column pinned to the right edge. It opens directly without adding an
  expandable transaction row and has an accessible label and tooltip.
- An adjusted transaction continues to show its original charge and clearly
  labels the personal amount and reimbursement status.
- In individual transaction tables, show a compact event label immediately to
  the right of the category. Selecting an existing event saves immediately;
  event creation belongs in event management.
- Do not show one event label on a collapsed merchant row because its underlying
  transactions may belong to different events.

## Projects and events

- Event settings allow editing name, type, start/end dates, budget, and status.
  Keep the event details view tabless and open these fields in a separate,
  compact `Edit event` dialog. Do not include a notes field. Date edits affect
  period visibility only and must not change exact transaction membership.
- Create events from the Projects & events panel before assigning individual
  transactions. The creation form includes name, type, dates, optional budget,
  and status; it does not include notes.
- Business trip is a distinct event type. Selecting it reveals a required
  destination field in both create and edit dialogs. Use a blue suitcase icon
  and blue transaction-event label to distinguish it from personal events.
- In a month view, show every business trip as its own event. In Latest year or
  All time, automatically combine two or more visible business trips sharing
  the same normalized destination into one destination group. A single trip
  remains an ordinary event card. The group is a computed view, not another
  stored event.
- Opening a business-trip group shows the same four summary metrics used by an
  individual event, followed by a centered list of its trips. Opening a trip
  from that list shows the normal event details and `Edit event`; use the clean
  back-arrow control to return to the destination group.
- When the selected scope contains no events, collapse Projects & events to its
  header with `No active projects` and the New event action. Loading and error
  states remain expanded so their messages are visible.

## Merchant management

- Permanent display-name and alias-category management belongs in the dedicated
  merchant-management experience, not an already crowded transaction modal.
- Show impact before saving: affected aliases, existing transactions, future
  exact matches, and whether categories differ inside one display identity.
- Transaction-specific category correction remains accessible from transaction
  details and must state that it does not change the permanent merchant rule.
- Creating, changing, or removing a recurring profile belongs in merchant
  management. Import review can add a new alias to an existing profile.
  The Recurring & commitments modal links to management for review.
- When a display identity contains several original merchant aliases, recurring
  management must show and save the included aliases explicitly.
- Removing a recurring decision requires confirmation, preserves transactions
  and the previous profile settings, and is distinct from an ended lifecycle.

## Income privacy

- Use the approved compact `Income & spending` panel: income, net spending,
  amount left, a spent/left allocation bar, and contextual monthly averages.
- Keep the panel vertically compact and use an eye-only icon with an accessible
  label for visibility; do not repeat `Hide income` as visible button text.
- Income and balance information can be hidden.
- The same control governs income cards, chart bars, legends, and tooltips.
- Do not reveal hidden income through secondary labels, accessibility text, or
  stale chart elements.
- Income comparisons are shown only where the reporting scope supports the
  all-card household calculation.
- Visual blurring alone is insufficient. Replace or remove sensitive accessible
  text while hidden so assistive technology and stale DOM content cannot expose
  the value.

## Recurring and commitments

- Keep Overview as the default and place the compact `Overview / Upcoming`
  switch inside the existing panel header.
- Upcoming shows three selectable month cards, followed by the selected
  month's dated payments. Mark estimates, annual payments, final installments,
  and installment progress explicitly; keep unknown amounts visible but out of
  totals. Label month-card subtotals `Known expected`, state how many unknown
  amounts are excluded, and surface the unresolved-source count next to the
  cards.
- Keep the desktop panel footprint stable when switching views. Use compact
  two-part month cards and scroll only the keyboard-labelled selected-month
  payment list; narrow layouts remain content-driven.
- Label a provisional fixed forecast `Based on first payment`; label a
  two-payment baseline `Estimate · developing`. Established projections remain
  `Estimate`, and imported values remain `Confirmed`.
- Keep unresolved forecast evidence in a neutral `Not forecast` section rather
  than presenting it as an error or silently adding it to expected totals.
- Period and historical month controls do not reload or move Upcoming. Card
  changes do, and stale values from the previous card scope must be hidden.

## Filters and navigation

- Keep timeframe controls visually separate from month and card selectors.
- Use the year/month grid picker for historical months rather than an
  ever-growing one-dimensional list. Keep the card menu anchored below its
  control and no wider than the control unless content requires it.
- The primary dashboard uses a header and content flow without a permanent
  sidebar. Put import, merchant, recurring, and other management destinations
  in the header's data-management menu.
- Preserve one shared filter state across dashboard panels and detail views.
- Category and card panels must reflect the selected timeframe accurately.
- Management/import actions should be discoverable without competing with the
  primary analytical content.

## Staged imports and observations

- Keep the staged-import steps visually distinct and show complete row status,
  reconciliation, coverage warnings, merchant decisions, and insertion preview
  before approval.
- Show proposed recurring alias membership in Merchants and Approve. Let the
  user deselect it before importing.
- Select controls in dense tables must match the surrounding typography, keep
  their arrow inset, and open above neighboring panels rather than behind them.
- Observation cards open their evidence without changing transactions or rules.
  Factual cards have no dismissal action. Only the explicitly reviewable types
  documented in `FINANCIAL_OBSERVATIONS.md` show a compact resolution action.
- For grouped reviewable cards, resolve individual findings rather than the
  whole group. Show the undo result outside the closed modal as a temporary
  action, and let opening a related transaction or recurring occurrence navigate
  to its real detail view.
- When no observation crosses its threshold, collapse the panel to its header
  with `No observations` or `No lasting patterns`. Keep loading and error states
  expanded so their messages remain visible.

## Accessibility and responsive behavior

- Every icon-only action requires an accessible label.
- Hover-only actions must also appear on keyboard focus and remain operable by
  keyboard.
- Sort controls must expose `aria-sort` or equivalent state.
- Do not rely on color alone to communicate category, warning, or selection.
- Tables may scroll horizontally rather than silently removing important data.
- Verify major interactions at desktop and narrow viewport widths.
