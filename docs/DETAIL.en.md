# Figurewright

Figurewright rebuilds mechanical drawings, dimensions, and reference geometry into editable STEP models. It is intended for mechanical engineers who need to restore an external shape, check installation space, or replace a missing supplier model with a parameterized reconstruction.

It is not a one-click image-to-production-CAD tool. Reliable results come from a traceable workflow: **drawing and dimensional evidence → parameterized modeling → STEP readback validation → multi-view review → quantitative comparison when a reference model is available**.

---

## Getting started

| Entry point | Action |
|---|---|
| Sidebar | Select **Figurewright** in the left sidebar, then choose **New drawing modeling session**. The panel also provides environment status, evolution logs, and modeling policies. |
| Mode selector | Select **Figurewright** in the top-bar mode selector when creating a session. |

Both entry points use the same modeling agent. Ordinary conversations are unaffected when Figurewright is not selected.

A working Python and OpenCascade environment is required. The environment panel reports missing components. Before creating an isolated environment in a project directory, review the commands and decide whether to proceed. Figurewright should not modify the system Python. Each computer requires its own environment check; installation time depends on the machine and network.

---

## What it can do

### Drawing-driven and parameterized modeling

- Inspect PDF pages for text, vector paths, and images, identify likely dimension pages, and render pages for review.
- Represent dimensions, ranges, and closed sections in a reusable parameter file instead of writing a new build script for every part.
- Build common boxes, cylinders, slots, arbitrary-section extrusions, phased Boolean operations, and patterns.
- Export AP214/mm STEP and read back solids, closed shells, bounds, volume, and cylindrical-surface evidence.

### Curved and complex external shapes

Implemented and tested capabilities include:

- **True-arc sections**: mixed lines and arcs for rounded outlines, annular grooves, and sheet-metal bend sections.
- **Multi-section lofts**: tapered and transition geometry. Each loft section currently uses one closed outer loop; holes should be cut explicitly after lofting.
- **Locally centered revolves**: radial-height profiles revolved around a specified local axis location for dishes, terminals, and rotational housings.
- **Analytic surfaces**: spheres, cones and frustums, tori, and cylindrical features with taper or an inner bore.
- **Selective fillets**: edge selection by location, direction, bounds, and length rather than always processing every edge.

Thin sheets and walls can be represented with layers, sections, and Boolean operations. This is not automatic sheet-metal shelling or unfolding.

### Validation, views, and reference comparison

- Validation checks more than file readability: solids, closed shells, dimensions, volume, and declared features are inspected.
- Top, front, side, and isometric views reveal issues that a single perspective can hide.
- With a supplier STEP, Figurewright can align models and measure both mine-to-reference and reference-to-mine surface distances, including outlier coordinates.
- Optional acceptance thresholds cover bidirectional mean and p95 distances, reference-surface coverage, and bounds deltas. A successful self-check is not treated as proof of visual equivalence.

---

## What the measured results mean

Two real parts were used for focused training. Supplier models were used for measurement and comparison; the delivered models were rebuilt from parameterized features.

| Part | Baseline surface coverage | Final surface coverage | Final bidirectional p95 | Final envelope |
|---|---:|---:|---|---|
| HFE88P-600 DC contactor | 67.90% | **96.83%** | **0.2588 / 0.4609 mm** | 104×76×105.1 mm, matching the reference size |
| NSP-320 power supply | 33.70% | **96.23%** | **0.7153 / 0.7773 mm** | 179×99×30 mm, matching the reference size |

Each side used 3000 surface samples for final acceptance:

- **Surface coverage** is the percentage of reference-surface samples within 1 mm of the reconstructed outer surface.
- **p95** means that 95% of samples are within the stated distance. It is not a maximum error or a guarantee for every point.
- Both cases met the training thresholds: coverage at least 95%, both p95 values at most 1 mm, and envelope-size deltas at most 0.1 mm.

For HFE, the main gains came from continuous rounded sections, a three-section loft, locally centered dished terminals, deep conical holes, and bottom annular recesses. For NSP, they came from true-radius bends, sheet layers, ventilation slots, fan geometry, terminal steps, and creepage walls.

**These measurements apply only to the two models and their sampling conditions. They are not a universal accuracy guarantee.** Simple extrusions and hole-and-slot parts generally need fewer iterations; complex surfaces, thin walls, and detail-heavy parts still require iteration and engineering review.

### How input quality affects the result

| Input | Reasonable expectation |
|---|---|
| Dimensioned orthographic or outline drawing | Labeled dimensions can be reproduced accurately; unmarked structures still require additional evidence or explicit assumptions. |
| Outline drawing plus rendered views | Major shape and proportions can be reconstructed; hidden internals cannot be determined from appearance alone. |
| Supplier STEP also available | Sections, surfaces, and locations can be measured and iteratively compared, making this the best case for appearance-focused training. |
| Specification table without an outline | Usually only an envelope is reliable; real internal structure cannot be inferred from the table alone. |
| Scanned or image-only PDF | Pages can be rendered, but dimensions and scale need closer engineering confirmation. Unverified dimensions should not drive the final model. |

---

## What it cannot guarantee

- **Class-A, G2, or production-grade freeform surfaces.** Fan blades and complex stamped grilles may be approximated with parameterized sections without reproducing the original surfaces exactly.
- **Hidden internal structure.** Internal layers, wall thickness, material, and assembly relationships remain uncertain without drawings, reference geometry, or explicit assumptions.
- **Exact threads, lettering, small clips, and every local fillet.** Local details can still differ by several millimeters even when p95 acceptance passes.
- **Every complex fillet.** Tangent edges, narrow faces, and Boolean-split edges can be rejected by the kernel. A requested fillet that was not executed should produce an explicit failure rather than a false pass.
- **Arbitrary loft correspondence.** Stable lofts require consistent point and edge ordering where possible. Multiple outer bodies, internal wall thickness, and interference need separate checks.
- **Every geometric region in one coverage number.** Current outer-surface comparison uses the main outer shell and triangulated sampling. Multiple outer bodies, internal cavities, and unsampled micro-features require additional review.
- **Manufacturing certification.** Figurewright is not a sheet-metal unfolding, tolerance-stack, material-certification, mold-validation, or assembly-interference certification tool.
- **Unverified critical dimensions.** Drawing labels, reference measurements, proportional estimates, and design assumptions must remain distinct and traceable.

---

## Evolution logs and modeling policies

Figurewright records **reviewable modeling evidence**; it does not train neural-network weights in the background.

- **Evolution logs** capture the problem, root cause, change, quantitative before/after measurements, and conclusion.
- **Modeling policies** turn engineering corrections or tested discoveries into executable steps and acceptance criteria for later retrieval.
- **Status matters**: `active` policies can participate in pre-model rule matching; `draft` policies are not yet mandatory rules.
- **Code and experience are separate**: new modeling code ships with the plugin, while local evolution logs and policies are not automatically copied to another user who installs the same npm package. A fresh installation starts with an empty local experience store.

“Learning through use” means retrieving more verified modeling strategies over time. It does not mean that correctness improves automatically without records, validation, and engineering review.

---

## Data storage and synchronization

Runtime data is kept outside the plugin package:

| Data | Default location |
|---|---|
| Evolution logs, policies, Python path, and sync settings | The `figurewright` user-data directory; on Windows, `%LOCALAPPDATA%\figurewright` |
| Project parameter files, STEP models, reports, and views | The caller-selected output directory, or the project/data-root fallback rules |
| Plugin upgrade or reinstall | Should not overwrite local experience stored outside the package |

Evolution logs and policies are sent through WebDAV only after **Cloud sync** is explicitly configured. Upload replaces the remote copy with local data after creating a backup; download merges records by ID rather than directly discarding local-only records.

Sync settings include an account and application password and must be protected. Use a revocable application password rather than the account's primary password. Without sync configuration, local learning is not automatically uploaded to a third-party community.

---

## FAQ

**Can the STEP be edited in other CAD software?**  
Yes. Figurewright exports standard AP214/mm STEP and retains reusable parameter files. Editability of complex freeform geometry still depends on the resulting B-Rep structure.

**Why does Figurewright ask for dimensions?**  
Critical dimensions should not be invented. Approximations are allowed when explicitly identified, but they are not supplier dimensions or manufacturing requirements.

**Do the environment and experience transfer automatically to another computer?**  
No. Python/OpenCascade must be checked on the new machine. Experience data requires backup, copying, or explicit synchronization; it is not included in the plugin package.

**What happens when the plugin is disabled?**  
Figurewright tools and modeling sessions are no longer provided. Existing STEP files, reports, and local experience data remain on disk. Ordinary DSH conversations do not require Figurewright mode.
