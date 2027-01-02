# Dependency Graph Architecture

This document explains how Buttress represents, builds, traverses, and queries the module dependency graph (`src/buttress/domain/graph.py` and `src/buttress/infrastructure/grimp_adapter.py`), and how architectural contracts evaluate rules over it.

Related docs: [Dependency Extraction](dependency-extraction.md), [Contracts Reference](contracts.md).

---

## 1. Data Model (`src/buttress/domain/graph.py`)

`DependencyGraph` is a directed multigraph-backed module graph storing:

| Type | Key Fields / Properties | Purpose |
| --- | --- | --- |
| `ImportSite` | `location: SourceLocation`, `symbol`, `alias`, `is_type_checking`, `is_lazy`, `is_dynamic`, `is_conditional` | Exact source-code location and context of a single import statement. |
| `DependencyEdge` | `source`, `target`, `sites: tuple[ImportSite, ...]`, `count`, `is_type_checking_only`, `is_lazy_only` | Aggregated directed dependency from `source` module to `target` module with all import sites. |
| `DependencyGraph` | `nodes: frozenset[str]` (`_nodes`), `_forward`, `_reverse`, `_module_paths: dict[str, Path]` | Immutable-style queryable graph constructed via `from_import_statements()` or `GrimpAdapter`. |

---

## 2. Graph Construction

### 2.1 Primary Construction (`DependencyGraph.from_import_statements`)

1. Registers every project module as a node (including isolated modules with zero imports).
2. For each resolved internal `ImportStatement`, adds or appends an `ImportSite` onto `DependencyEdge(source_module, resolved_target)`.
3. Filters edges dynamically during queries when `include_type_checking=False` (`not edge.is_type_checking_only`).

### 2.2 Grimp Integration (`src/buttress/infrastructure/grimp_adapter.py`)

`GrimpAdapter.build_graph()` can construct a `grimp.ImportGraph` for a package and convert it via `_convert_grimp_graph()` into Buttress's `DependencyGraph`, bridging Grimp-compatible package analysis with Buttress contract evaluators.

---

## 3. Graph Queries, Metrics, and Traversal Algorithms

```mermaid
flowchart TD
    G["DependencyGraph"] --> Q1["Direct: direct_dependencies() / direct_dependents()"]
    G --> Q2["Coupling: afferent_coupling() / efferent_coupling() / instability()"]
    G --> Q3["Reachability: transitive_dependencies() / transitive_dependents()"]
    G --> Q4["Paths: find_shortest_chain() / find_shortest_chains_to_targets() / find_all_chains()"]
    G --> Q5["Cycles & Depth: find_cycles() / topological_sort() / dependency_depth()"]
```

Key algorithmic guarantees in `DependencyGraph`:

- **Shortest Dependency Chains (`find_shortest_chain`, `find_shortest_chains_to_targets`):**
  Uses Breadth-First Search (BFS) from `source` to `target` (or a set of targets) with deterministic sorted neighbor iteration, returning the shortest module chain `["a", "b", "c"]`.
- **Cycle Detection (`find_cycles`, `cycles`):**
  Uses Tarjan's Strongly Connected Components (SCC) algorithm to identify all non-trivial cyclic components (and self-loops) in $O(V + E)$ time, plus `_find_cycle_path()` to extract representative cycle paths.
- **Deterministic Dependency Depth (`dependency_depth`):**
  Computes the maximum length of a simple dependency path from the requested module, processing reachable SCCs bottom-up. Depths are per-module; nodes in the same SCC can have different values. Larger SCCs use an exact bounded search because longest simple path is computationally intractable in the general case. If the search budget is exhausted, `GraphDepthCalculationError` is raised instead of returning an approximation.
- **Coupling & Instability:**
  - $C_a$ (`afferent_coupling`): incoming dependent count.
  - $C_e$ (`efferent_coupling`): outgoing dependency count.
  - Instability: $I = \frac{C_e}{C_a + C_e}$ (`0.0` when $C_a + C_e = 0$).

---

## 4. How Contracts Consume `DependencyGraph`

Every contract evaluator in `src/buttress/contracts/` implements `evaluate(graph: DependencyGraph, ...)`:

| Contract Type | Graph Operations Used |
| --- | --- |
| `forbidden` (`forbidden.py`) | Filters `ignore_imports` edges via `subgraph`/edge exclusion, then runs `find_shortest_chains_to_targets()` from `source_modules` to `forbidden_modules`. |
| `protected` (`protected.py`) | Queries `direct_dependents()` for protected packages and flags callers outside `allowed_importers`. |
| `layers` (`layers.py`) | Maps modules to ordered layer indices (supporting grouped layers, `dimensions`, `optional_layers`, `exhaustive`, `closed`, `ignore_imports`) and checks direct/transitive edges for upward or skipped-layer breaches. |
| `independence` (`independence.py`) | Checks pairwise reachability (`find_shortest_chains_to_targets()`) between independent module subtrees. |
| `acyclic_siblings` (`acyclic_siblings.py`) | Collapses sibling subpackages under `parent_package` (optionally `recursive`) and runs Tarjan SCC cycle detection. |
| `module_policy` (`module_policy.py`) | Evaluates `depends_on`, `cannot_depend_on`, `visibility`, `is_utility`, `is_unchecked`, and `public_interface` using `direct_dependencies()`, `direct_dependents()`, and `ImportSite.symbol`. |
| `public_interface` (`public_interface.py`) | Inspects `ImportSite.symbol` on incoming edges to `module_path` against `public_interface` (with `exclusive` enforcement). |
| `declarative` (`declarative.py`) | Matches `source_selector` / `target_selector` rules and `ignore_imports` over direct/transitive graph edges. |

---

## 5. Known Limitations

- `find_all_chains()` enforces a `max_depth` bound to prevent exponential path explosion on dense cyclic graphs.
- Exact longest-simple-path calculation can require exponential search for some SCCs. The bounded search reports `GraphDepthCalculationError` if it cannot finish, and never substitutes shortest-path distances or another approximation.
- `topological_sort()` raises a cycle error when cyclic dependencies exist; callers needing cycle-tolerant ordering use SCC-based `dependency_depth()` instead.
