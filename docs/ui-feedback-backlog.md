# UI feedback backlog

This document tracks user-reported presentation findings. Evidence uses synthetic
fixtures; private screenshots and account values are not copied here.

| ID | Finding | Status | Evidence / next step |
| --- | --- | --- | --- |
| UI-01 | Restore blue application accents. | Implemented | C7 rendered palette and real-route matrix cover light/dark, gray aliases and backdrop. |
| UI-02 | Restore semantic button styling and consistent rounded shapes. | Implemented | C7 same-role pixel, geometry and state comparisons. |
| UI-03 | Keep action buttons horizontal when they fit. | Implemented | C7 responsive layout tests cover narrow widths, wrapping, resizing and RTL. |
| UI-04 | Restore alert and status colors. | Implemented | C7 rendered semantic color matrix. |
| UI-05 | Keep each account adjustment action beside its own field section. | Implemented | Account callback and field/action geometry checks. |
| UI-06 | Remove duplicate selector captions and repeated locked explanations. | Implemented | Metering caption and period lock-hint assertions preserve tooltips. |
| UI-07 | Show validation as a focused alert without selected text or input appearance. | Implemented | Focused GTK suite verifies ALERT focus, nonselectable text and repeated reveal/lifecycle. |
| UI-08 | Restore classic inputs with persistent labels above them. | Implemented | 109 focused GTK checks cover native entries, persistent captions, raw submissions and F01–F13 initial geometry. |
| UI-09 | Make gray secondary button backgrounds slightly lighter. | Implemented | Shared opaque neutral palette supersedes alpha adjustment; rendered light/dark state checks cover secondary actions. |
| UI-10 | Open tariff editing in a modal. | Implemented | C11: 61 focused GTK checks cover retained overview, rate/default modal geometry, native date reload, explicit success completion, raw/context retention and exactly-once confirmation cleanup across Cancel/Escape/close/parent destruction; F01–F13 route matrix and household tariff flows pass. |
| UI-11 | Share neutral background, text and border colors across secondary actions, service dropdowns, classic inputs and the sidebar workspace picker. | Implemented | Four-role rendered matrix verifies background/text/border equality in light/dark normal, backdrop, hover, active, focus and disabled states. |
| UI-12 | Match ordinary input and selector heights to action buttons. | Implemented | Four-role actual allocations are 38 px for single-line controls; constrained form and automatic modal geometry checks remain passing. |
| UI-13 | Remove the extra button focus frame while preserving keyboard feedback. | Implemented | Light/dark Quick Report exterior/interior pixels and keyboard activation pass; compact copy, sidebar, banner and dropdown focus samples pass. |
| UI-14 | Standardize field rows and separate action containers. | Implemented | Allocated shared rows use 8 px internal and 16 px external/action gaps; real metering variants and dynamic onboarding checks pass. |
| UI-15 | Use consistent cards for substantive main content only. | Implemented | 70 live route/variant/width observations verify common 24 px padding/gaps and rendered edges; open headings/alerts/actions and standalone Details tables are explicit. Dashboard cards fit one or two columns; household pages use one scroll owner. |
| UI-16 | Keep heading buttons beside their title, including narrow layouts. | Implemented | Actual 450/760 content checks and long-title/three-command geometry verify exact 16/6 px gaps, full inline button slots and centered complete captions; hidden feedback leaves one 24 px header/card gap. |
| UI-17 | Keep History selected while viewing bill details. | Implemented | Real Dashboard/History callbacks retain the Details route and period, History-only selection and the correct Back destination/selection in both workspaces. |
| UI-18 | Keep History month names on one line when their natural width fits. | Implemented | Synthetic Ukrainian month is one Pango line at actual 450/760/1200 content widths; constrained long titles wrap completely with retained summaries and callbacks. |
| UI-19 | Use a third History summary column when five or more services fit. | Implemented | Measured natural-width thresholds select 3/2/1 columns; synthetic 450/760/1200 geometry, source order, resize, RTL, visibility and live legacy/household route checks retain complete text and callbacks. |
