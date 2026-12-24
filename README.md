# CallGraphDB (`cgm`)

**Code graph for AI agents on large PHP, Laravel and JS/TS/Vue codebases.** One Python file and a local
SQLite index; no database server. The project is CallGraphDB, the command is `cgm`.

**Website: [callgraphdb.pp.ua](https://callgraphdb.pp.ua/)** ·
[Getting started](https://callgraphdb.pp.ua/docs/getting-started/) ·
[Connect an agent](https://callgraphdb.pp.ua/docs/connect-agent/) ·
[Guides](https://callgraphdb.pp.ua/docs/) ·
[Comparisons](https://callgraphdb.pp.ua/compare/) ·
[Blog](https://callgraphdb.pp.ua/blog/) ·
[FAQ](https://callgraphdb.pp.ua/faq/)

A standalone, local code intelligence tool and MCP (Model Context Protocol) server for large PHP codebases. `cgm` parses PHP source files using Tree-sitter into an AST, extracts symbols and relationship edges, resolves inheritance hierarchies and call graphs in two passes (including lightweight receiver-type resolution), and persists everything into a queryable SQLite database.

The whole tool is a **single portable file** (`cgm.py`) with a local **project
registry** (`~/.cgm/registry.json`), convention-based database storage
(`~/.cgm/dbs/<project_name>.sqlite`), and multi-project support.

Its point is to let an AI agent answer *where is this defined*, *what calls this*
and *what does this call* from an index — exact line ranges instead of whole
files — rather than burning its context window on `grep` output.

## Quickstart

```bash
pipx install git+https://github.com/djstreet11/callgraphdb   # or, from a clone: pipx install .
cgm index myapp /path/to/project                 # ~25 s for 20k files; --incremental later
cgm find "OrderService"                          # where is it defined
cgm callers "App\Services\OrderService::save"   # what calls it
cgm code "App\Services\OrderService::save"      # just that method's source
cgm serve --project myapp                        # stdio MCP server for an agent
```

Step-by-step guides are on the website: [find callers](https://callgraphdb.pp.ua/docs/find-callers/),
[read the results](https://callgraphdb.pp.ua/docs/reading-results/), [trace a chain](https://callgraphdb.pp.ua/docs/trace/),
[update the index](https://callgraphdb.pp.ua/docs/update-index/), [use the dashboard](https://callgraphdb.pp.ua/docs/dashboard/).
This README is the full reference.

## What it does

| | |
|---|---|
| **Find, read, trace** | `find`, `file`, `code`, `callers`, `callees`, `impl`, `uses` — exact line ranges instead of whole files; every list capped at 100 rows with the true total. |
| **Honest edges** | Three buckets: in this codebase, external (built-ins, excluded code), unresolved with the raw expression. On a 20k-file legacy monolith: 84.9% / 5.8% / 9.3%. |
| **Legacy PHP** | No autoloader, Composer or PHP needed; syntax errors tolerated. Receivers typed from `new`, `@var`, properties, return types, docblocks, `catch`, `foreach`. |
| **Laravel** | Facades, the container, Eloquent (builder, relations, scopes, casts, accessors), routes as `route:` symbols, Blade, Livewire, events, jobs, policies. |
| **JS/TS/Vue, Nuxt, ExtJS** | Imports through tsconfig/Nuxt/Vite aliases, Vue templates, Nuxt auto-imports and pages, classic scripts, `Ext.define`. |
| **Across the stack** | A literal `$fetch('/api/x')` reaches the Laravel or Nitro route; an ExtJS template's `{source: 'form'}` event reaches the PHP form's handler. |
| **Callers you can trust** | Against a grep ground truth on a sample of methods from a private legacy monolith: confirmed callers recall 95.7% (precision 98.3%), 99.0% with possible callers. |
| **Agents** | 9 read-only MCP tools (`cgm_status` says how stale the index is); no re-indexing over MCP. |
| **Fast enough** | 20k PHP + 1k JS files: full index ~25 s, `--incremental` no-op ~0.5 s, a query ~0.06–0.2 s. |

## 1. Setup & Installation

### Requirements
- Python 3.12+ (the code uses 3.12 f-string syntax)
- `tree-sitter` 0.26, `tree-sitter-php` 0.24, `tree-sitter-javascript` 0.25,
  `tree-sitter-typescript` 0.23, `mcp` 2.x — the ranges are pinned in `pyproject.toml`
  (both libraries have broken their APIs between minor releases); `requirements.txt` holds
  the exact versions the self-test passes on. Without the two JS grammars, JS/TS/Vue files
  are skipped and PHP is indexed as before.

### Installation
```bash
pipx install .                 # installs the `cgm` command in its own venv
cgm --version                  # cgm 0.1.1 (index format 3)
cgm selftest
```

Or, for development, a local venv: `python3 -m venv .venv && .venv/bin/pip install -r
requirements.txt`, then run `.venv/bin/python cgm.py …`. `cgm.py` stays self-contained:
copying it to a machine with Python and the dependencies above is still enough.

License: MIT (`LICENSE`).

---

## 2. Project Registry & Convention Paths

`cgm` manages projects through a local registry and a convention-based directory layout:
- **Root directory**: `~/.cgm/` (auto-created on first use, mode `0700`: the indexes hold
  docblocks and expressions of your source code)
- **Database storage**: `~/.cgm/dbs/<project_name>.sqlite`
- **Registry file**: `~/.cgm/registry.json` (updated atomically via temp files and rename,
  under `~/.cgm/registry.lock` so concurrent runs never drop each other's entry)
- **Lock files**: `~/.cgm/<project_name>.lock` serialises indexing of one project; `remove`
  deletes it (and refuses while the project is being indexed)

### Registry Structure (`registry.json`)
The registry maps each project name to its precomputed index summary statistics:
```json
{
  "myapp": {
    "root_path": "/path/to/myapp",
    "db_path": "/home/you/.cgm/dbs/myapp.sqlite",
    "indexed_at": "2026-09-04T13:25:47.744400+00:00",
    "files": 19963,
    "symbols": 149114,
    "edges": 515632,
    "resolved_edges": 390626,
    "unresolved_edges": 125006,
    "clean_parse_files": 19870,
    "error_parse_files": 93
  }
}
```
All statistics are computed once at index time. `list` and `status` inspect this registry and never re-scan SQLite databases.

---

## 3. CLI Usage

The CLI (`cgm.py`) provides human-facing commands to index and query codebases directly from the terminal.

### Single-Project Defaulting
If only one project is registered in `~/.cgm/registry.json`, the `--project` flag may be omitted on all query commands (`find`, `code`, `callers`, `callees`) and `serve`. Once multiple projects are registered, omitting `--project` reports an error listing the available registered project names.

### Indexing (or Re-indexing) a Project
```bash
python cgm.py index <project_name> <path_to_php_codebase>
```
Example:
```bash
python cgm.py index myapp /path/to/myapp
```
Parses the codebase using Tree-sitter, builds inheritance and call graphs, creates `~/.cgm/dbs/myapp.sqlite`, and records index metrics into `~/.cgm/registry.json`.

Pass 1 runs across multiple processes, so a full index of 19,963 files takes
about 20 seconds. `index` prints a per-phase breakdown:

```text
Timing:
  - Pass 1 (parse):       14.45s
  - Pass 2 (resolve):      1.11s
  - Persist (SQLite):      2.89s
```

Project names must be 1–64 characters of `A-Z a-z 0-9 . _ -` and may not start
with a dot, because the name becomes a filename under `~/.cgm/dbs/`.

| Option | Effect |
|---|---|
| `--jobs N`, `-j N` | Worker processes for parsing. Default `min(cpu_count, 8)`; `1` forces a single process. Output is identical either way. Raising it past 8 did not help on a 10-core machine. |
| `--exclude PATTERN` | fnmatch pattern to skip, repeatable. Matches the whole relative path or any single segment: `--exclude vendor --exclude "*.stub.php"`. |
| `--incremental` | Update the index in place: files whose size and mtime are unchanged are not read, a changed stat is re-hashed, and only real content changes are re-parsed. A no-change run on 20k files takes ~0.6s. |

A `.cgmignore` file in the project root (one fnmatch pattern per line, `#` for
comments) is honoured in addition to `--exclude`. There are no default vendor
exclusions — skipping is always something you opt into.

### Removing a Project
```bash
python cgm.py remove <project_name>            # unregister and delete the index
python cgm.py remove <project_name> --keep-db  # unregister only
```

### Listing Registered Projects
Prints all registered projects in a compact, human-readable table:
```bash
python cgm.py list
```
**Example output:**
```text
Project    Files  Symbols    Edges  Resolved %  Indexed At                      
-------  -------  -------  -------  ----------  --------------------------------
myapp      19,963  194,940  518,044       81.0%  2026-09-09T14:09:19.948131+00:00
```

### Viewing Project Status
Displays detailed project metrics (including clean-parse and syntax-issue breakdowns) without re-scanning the database:
```bash
python cgm.py status myapp
```
**Example output:**
```text
Project:            myapp
Root path:          /path/to/myapp
Database:           /home/you/.cgm/dbs/myapp.sqlite
Last indexed:       2026-09-09T14:09:19.948131+00:00

Files scanned:      19,963
  - Clean parse:    19,870 (99.5%)
  - Syntax issues:  93 (0.5%)

Symbols extracted:  194,940
Edges (total):      518,044
  - Resolved:       419,721 (81.0%)
  - Unresolved:     98,323 (19.0%)
```

### Output Caps

`find`, `callers` and `callees` return at most **100 rows** by default, and say so
when there are more:

```text
-- showing 1-100 of 6645 symbols; narrow the query or page with --offset 100
```

This is the difference between `find "Manager"` returning 10 KB and returning
1.2 MB. Since the main consumer is an AI agent with a finite context window, an
uncapped result defeats the point of the tool. Use `--limit N` / `--offset N` to
page; `--limit 0` removes the cap and should only be used when redirecting to a
file.

When `callers` output is truncated it also appends a ranked breakdown:

```text
-- top callers by volume:
--      165  App\Generated\PriceRules::rule16
--      165  App\Generated\PriceRules::rule17
```

For a symbol with 39,641 call sites this answers "who depends on this" without
paging through any of them.

### Finding Symbols
Search by exact name, partial name, or list members of a class:
```bash
# When exactly one project is registered:
python cgm.py find "OrderService"
python cgm.py find "OrderService::addNote"

# Explicitly specifying project:
python cgm.py find "OrderService" --project myapp

# Paging
python cgm.py find "Manager" --limit 50 --offset 50

# Narrow by kind (repeatable) — 7,793 hits become 914
python cgm.py find "Manager" --type class
```
**Output format:**
```text
SYM | <fqn> | <signature> | <file>:<line_start>-<line_end>
```

Matches are every symbol whose FQN or class contains the query (`_` and `%` are literal).
Exact hits lead: the FQN itself, then that class's members, then symbols whose short name
is the query (`X::q`, `Ns\q`); everything else follows by file and line.

Searchable symbol kinds: classes, interfaces, traits, enums, methods, functions,
properties (`Class::$prop`), class constants and enum cases (`Class::NAME`), and
`file:<relative/path.php>` for code at file scope.

### Viewing Source Code
Extract the exact lines of code defining a symbol:
```bash
python cgm.py code "OrderService::addNote"
```

Unambiguous, up-to-date symbols return pure source. Two conditions produce a
`// [cgm warning]` header, because both previously caused silently wrong output:

**The FQN is declared in more than one file.** This is common in
legacy codebases, often because an IDE stub file (`.ide_stubs.php`)
redeclares classes with empty method bodies. `cgm` ranks candidates — hidden
files, `vendor/`, tests and stubs lose — and names the alternatives:

```text
// [cgm warning] 'AddressManager' is declared in 2 places; showing
// modules/managers/AddressManager.php:11-1030. Others: .ide_stubs.php:135-164
class AddressManager {
```

Pin a specific declaration when you want the other one:

```bash
python cgm.py code "AddressManager" --file ".ide_stubs.php"
python cgm.py code "AddressManager" --file "modules/managers/AddressManager.php" --line 11
```

**The file changed since indexing.** The stored line range may now point at
unrelated code, so the recorded sha256 is verified on every read:

```text
// [cgm warning] 'A.php' changed since indexing; line range 3-3 may be stale. Re-index.
```

### Listing a File's Symbols
```bash
python cgm.py file "modules/Kernel.php"
python cgm.py file "Kernel.php"          # a bare basename works too
```
Every symbol declared in the file, in declaration order — classes, methods, properties,
constants. This is the query that answers "what is in this file" without reading 1,454
lines of it.

```text
SYM | class     | Kernel | class Kernel | modules/Kernel.php:20-1453
SYM | constant  | Kernel::MAINTENANCE | const MAINTENANCE = '…' | modules/Kernel.php:22-22
SYM | method    | Kernel::init | static function init() | modules/Kernel.php:26-27
```

### Inheritance
```bash
python cgm.py impl "BaseManager"          # who extends / implements / uses it
python cgm.py uses "AddressManager" # what it extends / implements / uses
```
```text
EXTENDS    | VehicleManager | .ide_stubs.php:66
IMPLEMENTS | SomeClass              | modules/Some.php:12
```

`EXTENDS`, `IMPLEMENTS` and `USES_TRAIT` edges have been indexed all along, but the
only way to reach them was to run `callers` on a class — where 138 subclasses printed as
"callers". `callers` and `callees` are unchanged; these commands are additive.

### Finding Callers
Find all call sites that invoke a symbol:
```bash
python cgm.py callers "OrderService::addNote"
```
**Output format:**
```text
CALL | <from_fqn> | <file>:<line> | <edge_type>
```

On an Eloquent relation method, a property read counts as a call: `$user->posts`
loads `posts()` through `__get`, so it is listed as a `CALLS` row (raw expression
`$user->posts`). Only reads whose receiver is typed as a model count; a declared
property or a cast attribute of the same name shadows the relation, and assignments
(`$user->posts = …`) are not calls.

Relation names in strings count too: `Post::with('comments.author')` is a `CALLS` row to
`Post::comments` and one to `Comment::author` (raw expression `with('comments.author')`),
and so are `whereHas`/`has`/`doesntHave`/`whereRelation` & co., `withCount`/`withSum` & co.,
`without`, and `load`/`loadMissing`/`loadCount` on a model or an Eloquent collection. A
`:columns` suffix or `as alias` is ignored. Only strings on a receiver typed as a model,
or a builder or relation on a known model, count; a segment whose relation does not say
what it relates to ends the path.

Accessors and mutators count the same way (Laravel's own lookup order): `$user->full_name`
is a `CALLS` row to `User::getFullNameAttribute`, or to `User::fullName` when that method
returns `Illuminate\Database\Eloquent\Casts\Attribute`; an accessor wins over a cast or a
relation of the same name. `$user->full_name = …` is a row to `setFullNameAttribute`; writes
through an `Attribute` method make no row, since whether it has a setter is known only at runtime.

Events, jobs and policies count too. `event(new OrderPlaced($o))`, `Event::dispatch(new …)` and
`OrderPlaced::dispatch($o)` (an event when the class uses the events `Dispatchable` trait) are one
`CALLS` row per listener. Listeners come from `$listen`, `Event::listen(X::class, …)` and, as in
Laravel's discovery, public `handle*`/`__invoke` methods in `app/Listeners` that take the event.
`dispatch(new Job)`, `Bus::dispatch(…)` and `Job::dispatch()` (with the bus `Dispatchable`) are a
row to the job's `handle`. `$this->authorize('update', $post)`, `$user->can('edit-post', $post)`
and `Gate::allows('create', Post::class)` are a row to the policy method: `$policies`,
`Gate::policy`, else Laravel's guessed `App\Policies\PostPolicy`. An ability `Gate::define` gives
as `[X::class, 'm']` or `'X@m'` is a row to that method. In Blade, `@can('update', $post)`,
`@cannot`, `@canany([...], …)` and their `@else…` forms are the same rows, from the view; so are
`Gate::any([...], …)` and `Gate::none`. Closure listeners and gates and `$subscribe` make no row.

### Finding Callees
Find all symbols invoked by a method or function:
```bash
python cgm.py callees "OrderService::initDeliveryTime"
```
**Output format:**
```text
CALL | <to_fqn> | <file>:<line> | <edge_type>
CALL | (unresolved: <raw_expression>) | <file>:<line> | DYNAMIC_UNRESOLVED
```

Raw expressions in the output are flattened to a single line and bounded at 200
characters. They are verbatim source slices, so many contain
newlines and one can be 22 KB of inline SQL — emitted as-is, one row would
outweigh the entire capped page and break the one-row-per-line format.

### Tracing Several Hops

```bash
cgm trace "App\Services\PaymentService::charge"            # callers up to 3 hops, entry points first
cgm trace "App\Services\PaymentService::charge" --depth 5
cgm trace "front/api.ts:pay" --down --to "App\Services\PaymentService::log"   # one path
```

`ENTRY | <route or uncalled symbol> | N hops: <chain>` rows come first, then `UP n` / `DOWN n |
<fqn> | <call site> | <edge type> | via <fqn>` for every symbol reached (each once, by a shortest
path, so cycles end). Calls, routes (HTTP edges included) and includes are followed;
inheritance and unresolved calls are not. Capped at 100 rows with the true total; a walk stops
after expanding 5,000 symbols and says so.

### Laravel Routes
Every route a Laravel app registers in `routes/*.php` is a symbol `route:<VERB> <path>` with a
`ROUTE` edge to its controller action, so `callers` of a controller method lists the routes
that reach it and `find "route:GET /api/orders"` answers "what handles this URL":

```text
$ cgm.py callers "App\Http\Controllers\Dashboard\OrderController::all"
CALL | route:GET /dashboard/orders/all | routes/crud.php:5 | ROUTE
$ cgm.py code "route:GET /dashboard/orders/all"
// route: GET /dashboard/orders/all name=dashboard.order.all middleware=web,auth -> App\Http\Controllers\Dashboard\OrderController@all (via routes/dashboard.php:46)
Route::get('/all', 'all')->name('all');
```

The path carries the mount prefix (`RouteServiceProvider` chains with `$namespace`, Laravel
11+ `withRouting(api:, apiPrefix:)`) and every enclosing group (`prefix`, `name`/`as`,
`namespace`, `controller`, `middleware`, fluent or `Route::group([...])`), including groups
around an `include` of another route file. Actions: `[C::class, 'm']`, `'C@m'`, invokable
`C::class`, a method name inside `controller()`, `['uses' => ...]`; `resource`/`apiResource`
(with `only`/`except`) and `match` expand to one route per verb. A `Route::view` route has an
`INCLUDES` edge to its view; closure and `redirect` routes are symbols without an edge; a
computed URI segment is kept as `{expr}`.
Routes under `vendor/` are skipped — a package's mount prefix comes from its config.

A literal route name is a `ROUTE` edge from the code that names it to the route:
`route('x')`, `to_route('x')`, `redirect()->route('x')`, `Redirect::route`, `URL::route`,
`URL::signedRoute`/`temporarySignedRoute`, `url()->route` and Livewire's
`$this->redirectRoute('x')` — in PHP and in Blade (`{{ route('x') }}`). So `callers` of a route
lists the views and controllers that link to it. A name is looked up the way Laravel does
(the route registered last wins); a name no indexed route has is an external
`route:<name>` edge — a `vendor/` package route, or a stale link. `$request->route('post')`
(a route parameter) and computed names (`route($name)`) make no edge; a project that
declares its own global `route()` gets none either.

### Blade Views
A `*.blade.php` file is rewritten into PHP before parsing, so a view has edges like any other
file-scope code, attributed to its `file:` symbol (every view has one, calls or not). Calls in
`{{ }}` / `{!! !!}`, `@php`, directive arguments (`@if`, `@section`, `@class`, ...) and bound
component attributes (`:user="$post->author"`) keep their own lines. `@foreach` types its loop
variable like PHP's `foreach`, `@inject('x', Foo::class)` types `$x`, a `/** @var */` inside
`@php` works, and `$errors`, `$attributes`, `$slot` are typed in every view. Comments,
`@{{ }}`, `@verbatim`, e-mail addresses and CSS `@media` stay text, as in Blade.

View references are `INCLUDES` edges to the view's `file:` symbol: `@include*`, `@extends`,
`@each`, `@component`, `view('a.b')`, `View::make`, `->view()`/`->markdown()` in PHP and
`Route::view`. `<x-name>` follows Laravel's order: a `Blade::component` alias, a class under
`App\View\Components` (a `CALLS` edge to its constructor, else `render`), then the anonymous
`components/name.blade.php` / `name/index.blade.php`; `<x-ns::name>` uses
`Blade::anonymousComponentPath` / `componentNamespace` and `loadViewsFrom` registrations
(`bindings` kinds `view_ns`, `blade_anon`, `blade_ns`, `blade_alias`). So `callers` of a
partial lists who includes it, and `callees` of a page lists its layout, partials and calls:

```text
$ cgm.py callees "file:resources/views/pages/contact.blade.php"
CALL | file:resources/views/layouts/base.blade.php | resources/views/pages/contact.blade.php:1 | INCLUDES
CALL | global\route | resources/views/pages/contact.blade.php:9 | CALLS
CALL | file:resources/views/form/input/text.blade.php | resources/views/pages/contact.blade.php:23 | INCLUDES
```

A view nothing indexes is an external edge to the first path Laravel would try.

A view's own variables are typed by the code that renders it: `view('a', ['post' => $post])`,
`compact('post')`, `->with('post', $post)` / `->with([...])` / `->withPost($post)`,
`View::make`, a mailable's `->view('a', [...])`, `@include('a', [...])`, `@component`, `@each`
(its item is the collection's element), `View::composer('a.*', C::class)` with `$view->with()`
in `C`, and `View::share`. An `@include` or `@extends` also sees the variables of the view
rendering it, loop variables included. A variable is typed only when every site that passes
it agrees on one type; a site passing untyped or unreadable data (`view('a', $data)`) leaves it
untyped, as do a computed view name and a composer closure. Not read: custom
`Blade::directive`s.

### Livewire
A component class is any class extending `Livewire\Component`. Its view is the one its
`render()` names (`view('livewire.cart.cart-panel')`, stored as a `bindings` row of kind
`livewire_view`), or `livewire.<kebab-path>` when the project declares no `render()`; a
`render()` with a computed view name gives no view. In that view (and the views it
`@include`s, when every view including them belongs to the same component):

- `wire:click="save"`, `wire:submit.prevent="save"`, `wire:poll="refresh"` — any `wire:`
  event attribute, also on an `<x-…>` tag — is a `CALLS` edge to the component's method
  (raw expression `wire:click="save"`). `wire:model`, `wire:loading`, `wire:target`,
  `wire:key` and magic actions (`$refresh`, `$set(...)`, `$emit(...)`) make no edge.
- `$this->total()` calls the component; its public properties (the class's and its project
  ancestors' and traits') are view variables, typed like `$this->prop`.

`<livewire:cart.cart-panel :item="$x"/>` and `@livewire('cart.cart-panel')` are `CALLS` edges to
the component's `mount()`, else `render()`, else the class — `App\Http\Livewire\…` (2.x) or
`App\Livewire\…` (3.x), `Name\Index` too. An unknown component is an external edge to the class
in the namespace the project uses; `<livewire:styles/>`, `<livewire:scripts/>` and
`<livewire:is>` are none. A `wire:` action or `$this->` in a view no component renders is
`DYNAMIC_UNRESOLVED` (Livewire's own pagination views, a package's component partials).

```text
$ cgm.py callers "App\Http\Livewire\Cart\CartPanel::submit"
CALL | file:resources/views/livewire/cart/cart-panel.blade.php | resources/views/livewire/cart/cart-panel.blade.php:1 | CALLS
CALL | file:resources/views/livewire/cart/cart-panel.blade.php | resources/views/livewire/cart/cart-panel.blade.php:82 | CALLS
```

Not read: `Livewire::component('alias', X::class)` registrations, `@livewire(X::class)`,
`$wire.save()` / `@this.call('save')` in JavaScript, `wire:model` as a property reference,
computed properties (`getPostsProperty` as `$this->posts`).

### JS / TS / Vue Modules

The JavaScript, TypeScript and Vue files of a project (`.js .jsx .mjs .cjs .ts .tsx .mts .cts
.vue`) are indexed beside the PHP, in the same database and with the same commands. JS has no
namespaces, so FQNs are path based:

| Symbol | FQN |
|---|---|
| the module (its top-level code; `callers` = who imports it) | `file:frontend/composables/useApi.ts` |
| top-level function, class, exported const | `frontend/composables/useApi.ts:apiFetch` |
| method of a class or of a top-level object literal | `src/models/user.ts:User::load` |
| a function a composable/factory returns, a Pinia store's action or getter | `composables/useFormat.js:useFormat::formatCurrency`, `stores/auth.ts:useAuthStore::login` |
| a package export / a browser global (external) | `npm:axios:default::get`, `js:console::log` |
| a member of what an external call returns (external) | `npm:primevue/usetoast:useToast()::add`, `npm:@nuxtjs/i18n:useI18n()::t` |

Imports (`import`, `export … from`, `require()`, `import()`) are `INCLUDES` edges and are
followed for calls: relative paths, `tsconfig.json`/`jsconfig.json` `paths`, Nuxt's `~`/`@`/`~~`
and Vite's `@` (→ `resources/js` in a Laravel app, else `src`), barrels (`export * from`,
`export { default as x } from`). `this.m()` and `super.m()` reach the method up the `extends`
chain; `new X()` its constructor, else the class. A `.vue` file is parsed as its `<script>`
blocks in place, so line numbers are the file's.

**Vue templates and the Options API.** The root `<template>` of a SFC is read as well: mustaches,
bound attributes (`:x`, `v-bind`), directives (`v-if`, `v-for`'s source, `v-model`, custom `v-…`)
and handlers (`@click="save(1)"`, and `@click="save"`, which names the function without
calling it) are calls from `file:<x>.vue`, resolved against `<script setup>` bindings or, with
the Options API, the component's own members. `export default { methods, computed, data(),
hooks }` (or `defineComponent({...})`) gives each member a method symbol
`<x>.vue:default::name`, and `this.m()` inside them reaches the sibling. A component tag
(`<NewsCard>`, `<news-card>`, an alias in `components: { MyItem: Item }`) is an `INCLUDES` edge to
the imported component's file (a package component is external, e.g.
`npm:vue3-easy-data-table:default`); `<transition>`, `<slot>` & co. are skipped and an unknown
tag (`<NuxtLink>`, a globally registered one) is `(unresolved: <NuxtLink>)`. `defineProps` and
the other `<script setup>` macros are `npm:vue:<name>` externals.

```text
$ cgm.py callers "resources/js/components/DataTable.vue:reload"
CALL | file:resources/js/components/DataTable.vue | resources/js/components/DataTable.vue:105 | CALLS
```

Not parsed: `.d.ts`, `*.min.js`, minified or
>1 MB files, anything under `public/`, `dist/`, `build/` or `coverage/`.

```text
$ cgm.py callees "src/models/user.ts:User::load"
CALL | src/models/base.ts:Base::save | src/models/user.ts:5 | CALLS
CALL | npm:axios:default::get (external) | src/models/user.ts:5 | CALLS
CALL | (unresolved: this.missing()) | src/models/user.ts:5 | DYNAMIC_UNRESOLVED
```

`status` splits files and edge buckets by language, so the PHP numbers stay comparable:

```text
By language (edges counted in the file they sit in):
  PHP:       19,963 files, 515,484 edges -- in this codebase 84.9%, external 5.8%, unresolved 9.3%
  JS/TS/Vue: 964 files, 68,697 edges -- in this codebase 25.2%, external 16.0%, unresolved 58.8%
```

**Nuxt auto-imports** (composables/, utils/, stores/, shared/, server/utils, components/ by
path, and Vue's, Nuxt's, h3's and the configured modules' names as `npm:` externals) are
resolved from `nuxt.config.*` and the directory layout. **Results of calls:** a local bound once
in the file from a call (`const toast = useToast()`, `const { t } = useI18n()`,
`const auth = useAuthStore()`) or a chained `useRouter().push()` resolves to the member of what
the callee returns: for a project factory, the function its body returns in an object literal
(`return { formatCurrency }`) or a Pinia store's action, each a method symbol of the factory;
for an external callee, `<callee>()::member`. A name bound twice in the file, a missing member
and members of Vue's reactive wrappers (`ref('')`, `computed`) stay unresolved.

**Events:** `emit('x')`, `$emit('x')` and `this.$emit('x')` in a SFC are `CALLS` edges to what its
parents run on `@x`, through parents that re-emit, so `callers` of a handler lists the emits that
fire it. An inline `@x="n++"` has no target.

**Nuxt routes** come from file names. `pages/news/[slug].vue` is `route:PAGE /news/{slug}`,
`server/api/users/[id].get.ts` is `route:GET /api/users/{id}`, a handler without a method suffix
(and anything in `server/routes/`) is `ANY`; `[[x]]` is `{x?}`, `[...x]` is `{x*}`. A `ROUTE` edge
reaches the file, and a page's `definePageMeta` middleware is in its signature.

**HTTP calls reach backend routes**. A JS call whose callee is an HTTP verb member
(`api.get`, `axios.post`) or mentions fetch/api/http/axios/request (`$fetch`, `useFetch`,
`apiFetch`, `useApi`), with a string or template URL path as its first argument, gets a `ROUTE`
edge to the Laravel or Nitro route (never a `PAGE`) with that path and verb. The verb comes from
the member, else a literal `method:` option, else `GET`; a computed `method:` matches any verb. A
leading `${base}`, the query string and the hash are dropped; `${x}` segments fill only route
parameters. The route may carry extra leading literal segments (the client's base URL: `/posts`
→ `/api/v1/posts`); fewer win, then an `api` prefix. No route, or a tie, adds no edge. So
`callers "route:GET /api/v1/posts"` lists the frontend functions, next to the controller in
`callees`.

**Nested functions, classic scripts and ExtJS**. A function declared inside another
(`function refresh() {}` or `var act = function () {}` in an IIFE) is `<path>:name` when the file
binds that name nowhere else, and calls of it reach it. A file without `import`/`export` is a
classic script: its top-level functions, classes and objects are globals, so an undeclared
`doAjax()` in another file reaches the one script that declares it (two scripts: unresolved).
`Ext.define('App.view.X', {...})` is the class `<path>:App.view.X` with its function members as
methods (`statics` static); `extend: 'Y'` is `EXTENDS`; `this.m()` and `var me = this; me.m()`
climb the chain, `callParent()` is the parent's method of the same name, a listener's `this` is
the class. `Ext.create('X')` and `new X.Y()` reach the class (its `constructor`), `App.X.m()` a
static, `xtype: 'x'`/`ptype: 'x'` an `INCLUDES` edge to the class with that `alias`. ExtJS's own
classes and API are externals: `js:Ext::getCmp`, `js:Ext.data.Store`, `js:Ext.form.Panel::getForm`;
an xtype no `Ext.define` aliases (`textfield` in plain ExtJS) adds no edge.

**Form events** (a convention of some in-house PHP + ExtJS frameworks). A `.js` file under a `templates/` directory is the
template named by its path there (`templates/sub/X.js` is `sub/X`). A PHP class's
`getTemplate()` names the templates it loads: a literal or `self::class` passed to
`parent::getTemplate(...)` / `new Template(...)`, `'dir/' . get_class($this)`, `$this->prop` (the
property's literal default), the first parameter's literal default when it is passed on, the
class's own name (`get_class($this)`), or, through `parent::getTemplate($name)`, whatever the
parent's rule gives for this class; a class without `getTemplate()` inherits it. A template
pasted in with `//T:{key:Name}` belongs to the forms of the template pasting it. A call in a
template whose first argument is `{source: 'form', event: ...}` (`doAjax`) is a `CALLS` edge to
the `handleRequest` of every form loading the template (own or inherited, in-index only; the
request id picks the form at runtime), and, for a literal event, to `on<Event>()` when a
`handleRequest` up the chain builds `'on' . ucfirst($event)`. A `widget:` key (a widget's own
handler), any other `source`, and a template no class loads add nothing.

Not resolved yet (`(unresolved: …)`): globally registered components (`app.component`,
`Vue.component`), mixins (Vue's and ExtJS's), calls on parameters and on locals that are not a
call's result (`grid.getStore()`, `field.getValue()`), jQuery's `$`. Possible callers stay within a language: a PHP `$x->save()` is never
offered for a JS `save()` method.

### External References

An edge can resolve correctly and still point outside the index — PHP built-ins
(`DateTime`, `stdClass`, `Countable`), or code skipped by `--exclude`. On a legacy
monolith that is about 6% of the edges. They are marked:

```text
CALL | DateTime::__construct (external) | cli/import.php:41 | CALLS
```

`(external)` means *do not bother running `code` on it* — the target is real, but its
source is not in this index. It also catches inherited members: a codebase may declare
`class Date extends DateTime`, so `Date` is indexed while `getTimestamp` is not — the edge
names the built-in that declares it, `DateTime::getTimestamp (external)` (a small table of
PHP built-in class methods; an unknown external *parent class* counts only when it is the
sole one and no `__call` could take the call, an unknown external interface never).
And methods that exist only as a `@method` tag (Carbon's `addDays()`, served by `__call`):
`Carbon\CarbonInterface::addDays (external)`.
`index` and `status` report the count separately, so the resolution figure can be read
for what it is.

### Unresolved Edges Are Honest, Not Missing

An `(unresolved: ...)` row is a call whose receiver type could not be derived —
dynamic dispatch, a container lookup, a value returned from something untypeable.
`cgm` reports these rather than inventing a plausible target, which is why the
resolution ratio is not a flattering 100%. If you need the real
target at such a site, read the source there; the graph is not wrong, it is
declining to guess.

### Self-Test
```bash
python cgm.py selftest
```
Builds an index over a bundled 83-file PHP fixture (and a separate JS/TS/Vue one) in a temp
directory and asserts every bundled check — symbol extraction, inheritance and trait resolution, every
receiver-typing path, includes, top-level attribution, output capping, paging
(including past the end), disambiguation, staleness detection, line-range
integrity across exotic line breaks, expression flattening, external-reference flagging,
the `file`/`impl`/`uses` queries, the frozen `callers` output format, and JS/TS/Vue import
resolution and language-scoped possible callers. Needs no target
project and touches neither the registry nor any real code. Run it after any
change to `cgm.py`.

---

## 4. MCP Server

`cgm.py` includes the stdio-based MCP server. It exposes 9 read-only code intelligence tools over standard I/O (stdio) transport without requiring separate server scripts.

### Exposed MCP Tools
1. **`cgm_find(query, limit=100, offset=0, type="")`**: Search for PHP and JS/TS/Vue symbols (classes, interfaces, traits, enums, methods, functions, properties, constants) by exact name or partial query. If querying a class name, returns the class and all its declared members with signatures and line ranges.
2. **`cgm_code(fqn, file="", line=0)`**: Extract the exact source of one symbol (`Class::method`, `global\functionName`, `<path>:name`, `route:GET /path`…). Prefixes a `// [cgm warning]` line when the FQN is ambiguous or the file changed since indexing; pass `file` (and `line` for two declarations in one file) to read one of the alternatives it names. Never cached, so the staleness check runs on every call.
3. **`cgm_callers(fqn, limit=100, offset=0)`**: Find all call sites in the codebase that invoke a given fully-qualified PHP symbol.
4. **`cgm_callees(fqn, limit=100, offset=0)`**: List all symbols and methods called by a given fully-qualified PHP symbol. Returns resolved target symbols and dynamic unresolved expressions, with targets outside the index marked `(external)`.
5. **`cgm_file(path, limit=100, offset=0)`**: List every symbol declared in one file, in declaration order.
6. **`cgm_impl(fqn, limit=100, offset=0)`**: Types that extend, implement or use a class/interface/trait.
7. **`cgm_uses(fqn, limit=100, offset=0)`**: Types a class extends, implements or uses.
8. **`cgm_status()`**: When the index was built, its in-codebase / external / unresolved buckets per language, and how many indexed files were edited or deleted since.
9. **`cgm_trace(fqn, direction="up", depth=3, to="", limit=100)`**: Transitive callers or callees through calls, routes and includes, with entry points and their chains; or one shortest path with `to`.

All list-returning tools are capped (see [Output Caps](#output-caps)) and say so
when results are truncated. Results are cached in a bounded 256-entry LRU keyed on the
database file's identity, so a re-index invalidates it.

*Note: The `index` command is intentionally **not** exposed as an MCP tool to prevent AI agents from accidentally triggering heavy multi-file indexing passes.*

Ready-to-paste client registrations for Claude Code, Antigravity and Amp live in
[`examples/mcp/`](examples/mcp/). Agent-facing guidance on querying the graph well
lives in [`.claude/skills/cgm/SKILL.md`](.claude/skills/cgm/SKILL.md).

### Running the Server Directly
```bash
# Default project (when 1 project registered)
python cgm.py serve

# Explicit project
python cgm.py serve --project myapp
```

### MCP Registration Snippets

#### 1. Antigravity IDE (`~/.gemini/config/mcp_config.json`)
Antigravity nests server configurations inside the `"mcpServers"` dictionary:
```json
{
  "mcpServers": {
    "cgm-myapp": {
      "command": "/path/to/cgm/.venv/bin/python",
      "args": [
        "/path/to/cgm/cgm.py",
        "serve",
        "--project",
        "myapp"
      ]
    }
  }
}
```

#### 2. Amp (`mcp.json` or `~/.config/amp/settings.json`)
Amp configures servers either inside a skill/project `mcp.json` or through settings / CLI:

**In project/skill `mcp.json`:**
```json
{
  "cgm-myapp": {
    "command": "/path/to/cgm/.venv/bin/python",
    "args": [
      "/path/to/cgm/cgm.py",
      "serve",
      "--project",
      "myapp"
    ]
  }
}
```

**In global Amp settings (`~/.config/amp/settings.json`):**
```json
{
  "amp.mcpServers": {
    "cgm-myapp": {
      "command": "/path/to/cgm/.venv/bin/python",
      "args": [
        "/path/to/cgm/cgm.py",
        "serve",
        "--project",
        "myapp"
      ]
    }
  }
}
```

**Via Amp CLI:**
```bash
amp mcp add cgm-myapp -- /path/to/cgm/.venv/bin/python /path/to/cgm/cgm.py serve --project myapp
```

---

## 5. Web Dashboard

`cgm.py` includes a local, browser-based web dashboard (`ui`) providing point-and-click management of projects, re-indexing, and interactive code-graph exploration without remembering CLI syntax.

### Starting the Dashboard
```bash
python cgm.py ui [--port 8420]
```
- Starts the local web dashboard bound **strictly to `127.0.0.1:<port>`** (default: 8420).
- Automatically prints the access URL (`http://127.0.0.1:8420/`) and launches it in your default web browser (`webbrowser.open()`).
- Runs in the foreground; stop anytime with `Ctrl+C`.

### Security & Architecture
- **Strictly Localhost-Only (`127.0.0.1`)**: Hardcoded to bind only to `127.0.0.1` (never `0.0.0.0` or external LAN IPs). Zero network exposure for local proprietary source code.
- **`Host` header validation**: Binding to `127.0.0.1` keeps the port off the network but does *not* stop DNS rebinding — a malicious page can point a hostname it controls at `127.0.0.1`, after which the browser treats the dashboard as same-origin and the page can read `/api/projects/<name>/code` (your source) and POST to index arbitrary paths. Requests whose `Host` is not `127.0.0.1`, `localhost` or `::1` are rejected with `403`. POSTs (which start indexing) also need the `X-CGM-Request: 1` header the dashboard sends (a cross-origin page cannot add it without a CORS preflight, which is never answered), an `Origin` — if any — equal to the dashboard's own scheme, host and port (`403` otherwise, so a page on another localhost port is refused too), and `Content-Type: application/json` (`415` otherwise). The dashboard can index any path the user can read: that is by design, and why it stays on localhost.
- **Zero New Dependencies**: Uses standard library `http.server.ThreadingHTTPServer`, `urllib.parse`, and `json`.
- **Single-File Portable**: All HTML, modern dark-mode CSS, and vanilla JS are embedded inside `cgm.py`. No npm, no React, no build steps.

### Features & Views
1. **Projects Overview (`/`)**:
   - Tabular summary of all registered projects from `~/.cgm/registry.json`: Project name, Files, Symbols, Edges, Resolved %, and Last Indexed timestamp.
   - Project name links directly to the detailed project view (`/project/<name>`).
   - **"Add Project" Form**: Plain-text inputs for `Project Name` and `Absolute Root Path` with an `Index Project` button. Runs synchronous two-pass AST extraction and updates the registry on completion.
2. **Project Detail Page (`/project/<name>`)**:
   - Detailed metric cards matching `status` (Total files scanned, clean parses vs syntax issues, extracted symbols, total edges, and call graph resolution percentages).
   - **"Re-index Project" Button**: Re-indexes the project using the stored filesystem root path with an elapsed timer modal.
   - **Symbol Intelligence Explorer**:
     - Real-time search box supporting exact symbol names, partial names, or class names.
     - Split master-detail explorer layout: search matches on the left, tabbed inspector on the right.
     - **Source Code View**: Monospace code display with line numbers and single-click copy button.
     - **Incoming Callers Table**: Lists call sites invoking the symbol, with caller FQNs, file:line locations, and edge types (`CALLS`). Clicking a caller immediately navigates to it. The badge shows the true total while the table shows a capped page plus an explicit `Showing 100 of 39,641 callers` row — rendering one row per caller previously meant building tens of thousands of DOM nodes.
     - **Outgoing Callees Table**: Lists all symbols called by the method, categorizing resolved targets (`CALLS`) and unresolved dynamic expressions (`DYNAMIC_UNRESOLVED`).
     - **Warnings**: ambiguity and staleness warnings appear above the source, and clicking a specific search result shows *that* declaration rather than the highest-ranked one.

### Internal JSON API
The dashboard is backed by a lightweight internal JSON API:
- `GET /api/projects`: List all registered projects with summary statistics.
- `GET /api/projects/<name>`: Retrieve detailed statistics for a specific project.
- `POST /api/projects`: Register and index a new project from `{"name": "...", "path": "..."}`.
- `POST /api/projects/<name>/reindex`: Re-index an existing project using its stored `root_path`.

Both POSTs require `X-CGM-Request: 1` and `Content-Type: application/json`.
- `GET /api/projects/<name>/find?q=<query>[&limit=&offset=]`: Query symbols by name or pattern.
- `GET /api/projects/<name>/code?fqn=<fqn>[&file=&line_start=]`: Fetch exact source lines. `file`/`line_start` pin one declaration when the FQN is ambiguous.
- `GET /api/projects/<name>/callers?fqn=<fqn>[&limit=&offset=]`: Query incoming call edges.
- `GET /api/projects/<name>/callees?fqn=<fqn>[&limit=&offset=]`: Query outgoing call edges.
- `GET /api/projects/<name>/file?path=<path>[&limit=&offset=]`: Symbols declared in one file.
- `GET /api/projects/<name>/impl?fqn=<fqn>[&limit=&offset=]`: Types extending/implementing/using it.
- `GET /api/projects/<name>/uses?fqn=<fqn>[&limit=&offset=]`: Types it extends/implements/uses.

Paged responses carry `total`, `offset`, `limit`, `returned` and `truncated`, so a
client can show the true count alongside a capped page. `code` responses carry
`stale`, `ambiguous` and `alternatives`. The rendered text form is available as
`raw` on every response.

---

## 6. SQLite Schema

Each project database (`~/.cgm/dbs/<project_name>.sqlite`) maintains the exact SQLite schema:

### `symbols` Table
| Column | Type | Description |
|---|---|---|
| `id` | INTEGER PRIMARY KEY | Autoincrementing ID |
| `fqn` | TEXT NOT NULL | Fully qualified name (`App\Service\Foo::bar`, `Foo::$prop`, `global\my_func`) |
| `type` | TEXT NOT NULL | `class`, `interface`, `trait`, `enum`, `method`, `function`, `property`, `constant`, `enum_case`, `file`, `route` |
| `file` | TEXT NOT NULL | Relative path to file from project root |
| `line_start` | INTEGER | 1-indexed starting line number |
| `line_end` | INTEGER | 1-indexed ending line number |
| `signature` | TEXT | Clean single-line signature |
| `docblock` | TEXT | Preceding docblock/comment if present |
| `visibility` | TEXT | `public`, `protected`, `private`, or NULL for free functions |
| `is_static` | INTEGER | 1 if static, 0 otherwise |
| `is_abstract` | INTEGER | 1 if abstract, 0 otherwise |
| `parent_class` | TEXT | FQN of containing class for methods |
| `file_hash` | TEXT | SHA-256 of the source file; verified on every `code` read to detect staleness |
| `indexed_at` | TEXT | ISO-8601 UTC timestamp of indexation |
| `return_type` | TEXT | Methods/functions: return type (declared, else `@return`), fully qualified, `static` for `static`/`self`/`$this`, `Rel<\Model>` for an Eloquent relation; with nothing declared, inferred from the `return` statements — `static` for `return $this`, else a JSON object (`{"ns","cls","a","r"}`: namespace, class, the imports used, one receiver descriptor per return) typed lazily in pass 2; properties: declared type; classes: facade/`@mixin` forwarding targets. Used in pass 2 to type receivers |

**FQN conventions.** Methods `Class::method`; properties `Class::$prop`; constants
and enum cases `Class::NAME`; free functions `global\name` or `Namespace\name`;
statements at file scope belong to the synthetic symbol `file:<relative/path.php>`.

### `edges` Table
| Column | Type | Description |
|---|---|---|
| `id` | INTEGER PRIMARY KEY | Autoincrementing ID |
| `from_fqn` | TEXT NOT NULL | Calling symbol FQN |
| `to_fqn` | TEXT | Target symbol FQN (NULL when unresolved) |
| `edge_type` | TEXT NOT NULL | `CALLS`, `EXTENDS`, `IMPLEMENTS`, `USES_TRAIT`, `INCLUDES`, `ROUTE`, `DYNAMIC_UNRESOLVED` |
| `raw_expression` | TEXT | Raw source snippet (always populated for unresolved calls) |
| `file` | TEXT | Relative path where the edge occurs |
| `line` | INTEGER | 1-indexed line number |
| `is_external` | INTEGER | 1 when `to_fqn` resolved but no such symbol is indexed |
| `callee_name` | TEXT | Lower-cased method name of an unresolved `$x->name()`; feeds possible callers |

### `files` Table
| Column | Type | Description |
|---|---|---|
| `file` | TEXT PRIMARY KEY | Relative path |
| `file_hash` | TEXT NOT NULL | SHA-256; drives `--incremental` |
| `has_error` | INTEGER | 1 if tree-sitter reported a syntax issue |
| `indexed_at` | TEXT | ISO-8601 UTC timestamp |
| `size`, `mtime_ns` | INTEGER | Stat at indexing time; unchanged stat = file skipped by `--incremental` |

Records **every** scanned file, including those declaring no symbols. Deriving
hashes from the `symbols` table alone made symbol-free files look
new on every incremental run.

### `meta` Table
Key-value storage for index metadata: `root_path`, `indexed_at`, `exclude_patterns`, `index_format` (bumped when stored values change meaning; `--incremental` on an older format does one full rebuild).

### `bindings` Table
Laravel container bindings, global class aliases, the auth user models, the `@method`
tags and the Eloquent attribute casts found in the indexed code; pass 2 uses them to type `app(X)->m()`-style receivers,
key-only facades, global names, `user()` calls, magic methods (`now()->addDays()`) and model
attributes (`$post->published_at->format()`).
| Column | Type | Description |
|---|---|---|
| `abstract` | TEXT | Container key (`log`), class/contract FQN, alias name (`DB`), guard name (`''` = default guard), `Class::method`, or `Class::attribute` |
| `concrete` | TEXT | FQN of the class it resolves to; for `method`, the class it returns, `static`, or `''`; for `cast`, the class the attribute reads as, `class:X` for a cast class, or `''` |
| `kind` | TEXT | `key` \| `class` \| `alias` \| `auth` (a guard's user model, from `config/auth.php`) \| `method` (a class docblock's `@method` tag) \| `cast` (a model's `$casts`/`casts()`/`$dates`/`$timestamps`) \| `view_ns` (view namespace → directory) \| `blade_anon` (anonymous component prefix, `''` for none → directory) \| `blade_ns` (component prefix → PHP namespace) \| `blade_alias` (component tag → class) |
| `file`, `line` | TEXT, INTEGER | Where it is declared; `--incremental` replaces a file's rows |

A binding in project code overrides `vendor/`; two different concretes on the same side
leave the abstract unbound (the call stays `DYNAMIC_UNRESOLVED`).

### Indexes
`symbols(fqn)`, `symbols(parent_class)`, `symbols(file)`, `edges(from_fqn)`,
`edges(to_fqn)`, `edges(file)`. `ANALYZE` runs after bulk insert. A full index is
built in a temporary file and moved over the old one, so readers never see a half-built index.

---

## 7. Engineering Decisions & Architecture

1. **Single-File Consolidation (`cgm.py`)**:
   `cgm.py` remains 100% self-contained (CLI, MCP, Web Dashboard).
2. **Strict 127.0.0.1 Binding**:
   The dashboard server hardcodes `'127.0.0.1'`. There is no CLI flag or configuration option to bind to `0.0.0.0` or LAN interfaces, guaranteeing local-only containment of source code.
3. **Zero New Dependencies**:
   Built entirely on standard library modules (`http.server.ThreadingHTTPServer`, `urllib.parse`, `webbrowser`, `json`).
4. **Client-Side SPA Routing with History Support**:
   The dashboard serves both `/` and `/project/<name>` from the embedded application shell with HTML5 `history.pushState` routing. Direct bookmarks, refreshes, and browser forward/back buttons work seamlessly without full page reloads.
5. **Dual-Format API Responses**:
   Internal API endpoints return structured JSON (`symbols`, `callers`, `callees`) alongside `raw` CLI strings, ensuring human-friendly UI tables while enabling automated benchmark validation.
6. **Synchronous Blocking Index Requests**:
   Indexing requests block until completion, matched by a client-side progress modal with an animated spinner and elapsed timer.
7. **Centralized Registry & Conventions**:
   Eliminated manual `--db` and `CGM_DB_PATH` flags. DBs live at `~/.cgm/dbs/<project_name>.sqlite`, registered in `~/.cgm/registry.json`.
8. **Atomic Registry Writes**:
   To prevent corruption upon interruptions, `registry.json` is written to a process-unique temporary file in `~/.cgm/` and replaced atomically via `os.replace`.
9. **Cached Index Metrics**:
   Summary counts (files, symbols, edges, resolved ratios, parse error counts) are computed once at indexation time and cached in `registry.json`. `list` and `status` queries never open or scan the SQLite database.
10. **Smart Single-Project Defaulting**:
    If exactly one project exists in `registry.json`, `--project` is optional for queries and `serve`. If multiple projects exist, omitting `--project` displays an informative error listing all registered projects.
11. **Bounded LRU Query Caching in MCP Server**:
    Long-lived MCP server processes cache tool responses to avoid redundant SQLite roundtrips. The cache is a 256-entry LRU; an unbounded dict retained every result — including multi-megabyte ones — for the life of the process.
12. **Tree-sitter Python C-Extension Memory-Safety**:
    AST traversal uses `TreeCursor` to convert the AST to a lightweight pure-Python representation in a single top-down pass. Line numbers are computed via binary search on precalculated newline offsets to avoid calling C-level point accessors that trigger GC segmentation faults.
13. **Lightweight Receiver-Type Resolution**:
    Resolves member calls to `DeclaredClass::method` across inheritance hierarchies without full type inference. Sources, in order of confidence: declared parameter type hints; `$x = new Foo()`; `@var` docblocks; `clone`; a `catch (Foo $e)` variable (single-type catches only); and the return type of a producing call — declared, else `@return`, else inferred from the callee's `return` statements when they all agree on one type (`null`/`false` branches and nested closures aside; an array, an untyped variable or a cycle gives none) — followed along whole chains (`$this->repo()->query()->first()->m()`), with `static`/`$this` keeping the receiver's type. `a ?? b`, `a ?: b` and `c ? a : b` take the type both sides agree on — a `null` or `[]` side adds nothing (`$posts ?? collect()`, `$x ?? null`) — and when they disagree the variable keeps what it was before the assignment. A union, a `mixed`/`object` member or a `@template` variable gives no type, and a chain whose type is an indexed class without the method stays unresolved (a base-class return type such as `getInstance(): Base` returning `new static`). Eloquent models, builders and relations are recognised by ancestry and routed like Eloquent's `__call` (model → builder → local scope → query builder). A pre-scan records assignments per line, and a call site consults the most recent assignment at or before its own line rather than a single whole-body guess. This is flow-insensitive by design — a branch's assignment leaks past the branch — which is the usual trade-off at this altitude. Where no type can be derived the edge stays `DYNAMIC_UNRESOLVED`; the ratio is not inflated with guesses.
14. **Bounded Output**:
    Every query path caps its result set (100 rows by default) and states the true total when truncating. `cgm` exists to conserve an agent's context window; an uncapped `find` on a large codebase emitted 1.2 MB and an uncapped `callers` on a hot symbol emitted 5 MB, which defeats the tool's entire purpose.
15. **No Silent Guessing**:
    Legacy codebases declare many FQNs in more than one file, often through an IDE stub file redeclaring classes with empty bodies. Candidates are ranked (hidden files, `vendor/`, tests and stubs lose) and the alternatives are always named in the output. The recorded `file_hash` is verified on every `code` read, so a file edited after indexing is reported rather than silently returning an unrelated slice.
16. **Parallel, Deterministic Indexing**:
    Pass 1 runs in a process pool; only plain dataclasses cross the process boundary, never Tree-sitter C nodes. Files are handed out in chunks of 200 to amortise IPC, and chunk results are reassembled in submission order so an index is reproducible regardless of worker scheduling — verified by comparing a `--jobs 1` index against a parallel one down to rowid order.
17. **Incremental Re-indexing**:
    `--incremental` updates the database in place. A file whose size and mtime match the index is not read; a changed stat is re-hashed; only a real content change is re-parsed and resolved against the full symbol table, and its rows are replaced in one transaction. Edges that target a symbol which appeared or disappeared get their `is_external` flag flipped. A self-test check asserts the result equals a full rebuild. Edges of untouched files are kept as they are.
18. **Honest External References**:
    An edge can resolve correctly and still point outside the index — PHP built-ins, or code skipped by `--exclude`. Marking them (`is_external`, computed during insert from the resolver's symbol set) keeps the resolution figure meaningful and tells an agent not to attempt `code` on a target it cannot get. Generic by design: no maintained list of built-in classes to fall behind, and it covers excluded vendor code for free.
19. **Additive Commands over Format Changes**:
    Inheritance got its own commands (`impl`, `uses`) rather than re-labelling `callers`. The `CALL | ` prefix and `callers`/`callees` returning every edge type are documented and parsed elsewhere; a self-test check pins that behaviour.
20. **One Persistence Path**:
    `persist_index` is shared by `run_index` and the self-test. They previously had separate copies of the insert statements, and the self-test silently skipped the `is_external` column as a result.
21. **Routes as a Step of Their Own**:
    What a route file registers depends on other files — the prefix its mount gives it and the group an `include` of it sits in (one file may be included under many controllers). Routes are therefore collected after pass 1 by walking from the mounts through includes, not per file; they are few, so `--incremental` rebuilds them whole on every update. `route('name')` references are resolved in pass 2 against the route names, so the resolver sees the routes before any edge is resolved (in `--incremental` too).
22. **High-Performance Batch Persistence**:
    Batch insertion with `PRAGMA synchronous = OFF` and `PRAGMA journal_mode = MEMORY` into a temporary file, followed by `ANALYZE` and an atomic `os.replace` over the old index, indexes ~20,000 files and >500,000 edges in ~21 seconds.

---

## 8. Validation

`cgm selftest` asserts the bundled checks; `cgm selftest --corpus tests/corpus` indexes a public
synthetic tree (legacy PHP, Laravel, Nuxt, ExtJS) and diffs every stored row against
`tests/golden.tsv`. Rules for changing the code are in [`AGENTS.md`](AGENTS.md).

The figures quoted from a "legacy monolith" were measured on private codebases that are not part
of this repository, so they cannot be reproduced from it; the self-test and the corpus can.
