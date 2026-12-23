---
name: cgm
description: Explore a large PHP codebase through the cgm code graph instead of reading files. Use when working in an indexed PHP project and you need to find a symbol, read one method's body, or find a method's callers and callees — especially in a legacy monolith where grep is slow and files are long. Also covers indexing a new project, re-indexing after edits, and reading cgm's warning output correctly.
---

# cgm — PHP code-graph lookups

`cgm` answers "where is this defined", "what calls this", and "what does this
call" from a prebuilt SQLite index, returning exact line ranges instead of whole
files. Prefer it over `grep`/`Read` for those three questions in an indexed PHP
project.

Run everything through the project venv:

```bash
.venv/bin/python cgm.py <command>
```

For many queries in a row, `.venv/bin/python -m cgm <command>` (from the cgm checkout) or an
installed `cgm` is about twice as fast (~0.06 s vs ~0.15 s): it reuses cached bytecode, while
`python cgm.py` recompiles the 850 KB file every run.

`--project <name>` is optional when exactly one project is registered.

## Choosing a command

| You want | Command |
|---|---|
| Locate a class, method, function, property or constant | `find "<query>"` (add `--type class` to cut noise) |
| See what is in a file, without reading it | `file "<path>"` |
| Read one symbol's body | `code "<fqn>"` |
| Who calls this (blast radius before a change) | `callers "<fqn>"` |
| What does this depend on | `callees "<fqn>"` |
| Which entry points (routes, scripts, JS handlers) reach this, over several hops | `trace "<fqn>"` (`--depth N`, default 3) |
| Everything this reaches, several hops down | `trace "<fqn>" --down` |
| How does A get to B | `trace "<A>" --down --to "<B>"` (one shortest path, or "no path within N hops") |
| Which controller handles a URL (Laravel) | `find "route:GET /api/orders"`, then `callees` |
| Which frontend code calls an API route (and so a controller) | `callers "route:GET /api/v1/posts"` (`$fetch`/`useFetch`/`api.get('/x')` calls with a literal path) |
| Which file serves a Nuxt URL | `find "route:PAGE /news"` or `find "route:GET /api/x"` (handlers: `ANY` without a method suffix) |
| Who renders / includes a Blade view; what a view uses | `callers` / `callees "file:resources/views/a/b.blade.php"` |
| Who extends / implements / uses this type | `impl "<fqn>"` |
| What does this type extend / implement / use | `uses "<fqn>"` |
| List projects / show metrics | `list`, `status <project>` |

FQN forms: `Class::method`, `Namespace\Class::method`, `Class::$property`,
`Class::CONSTANT`, `global\functionName`, `Namespace\functionName`, and
`file:<relative/path.php>` for code at file scope, `route:GET /full/path` for a Laravel
route (its `callers` row in a controller method reads `| ROUTE`; `code` on it starts with a
`// route:` line giving the name, middleware and the include it came through; `callers` of a
route lists the code and views that link to it with `route('name')`, and an external
`route:<name>` target is a name no indexed route registers). A Blade view is
the `file:` symbol of its path (view `a.b` → `file:resources/views/a/b.blade.php`); `@include`,
`<x-…>` and `view()` reach it as `INCLUDES`, a class component as `CALLS` to its constructor.
A view's variables are typed from what the controllers, includes and composers pass it, so
`$post->title()` in a view resolves when every renderer agrees on `$post`'s class.
JS/TS/Vue modules (Nuxt/Vite frontends, ExtJS) are indexed too: `file:<path>` is the module
(`callers` = who imports it), `<path>:name` a top-level function/class/exported const,
`<path>:Class::method` a method — e.g. `code "frontend/composables/useApi.ts:apiFetch"`. Calls
into packages read `npm:<pkg>:<name> (external)`, browser globals `js:<name> (external)`.
A `.vue` file's template is read too: `{{ f() }}`, `:x="g()"`, `@click="save"` are calls from
`file:<x>.vue`, and `<NewsCard>` is an `INCLUDES` edge to the component's file, so `callers
"file:components/NewsCard.vue"` lists where it is used. Options API members are
`<x>.vue:default::method`. Nuxt auto-imports resolve to the project's composables/components
or to `npm:` externals. A composable's returned function or a Pinia action is
`<path>:useX::name` (`callers "stores/auth.ts:useAuthStore::login"`); a member of an external
call's result reads `npm:primevue/usetoast:useToast()::add (external)`. ExtJS: an
`Ext.define`d class is `<path>:App.view.X` (`find "App.Form"`), a function nested in an IIFE is
`<path>:name`, a classic script's top-level function is reached from every file
(`callers "static/js/main.js:doAjax"`); ExtJS's own API reads
`js:Ext::getCmp (external)`. Form events: `callers "OrderForm::handleRequest"` (or
`callers "OrderForm::onSave"`) lists the template functions whose `doAjax({source: 'form',
event: 'Save'})` reaches it; a template shared by many forms (`Common.js`) points at
each of their handlers. Globally registered components and calls on parameters stay
`(unresolved: …)`.
Livewire: `callers` of a component method lists the `wire:click="m"` / `$this->m()` sites in
its view; `<livewire:a.b>` / `@livewire('a.b')` call the component's `mount()`.

## Working effectively

Start broad, then narrow. `find` matches substrings, so a short query in a
monolith can match thousands of symbols:

```bash
.venv/bin/python cgm.py find "OrderService" --type class
.venv/bin/python cgm.py file "src/Order/OrderService.php"   # everything it declares
.venv/bin/python cgm.py code "OrderService::submit"
.venv/bin/python cgm.py callers "OrderService::submit"
```

When you are orienting in unfamiliar code, `file` is usually the cheapest first move: one
call gives you every declaration and its line range, and you then fetch only the bodies
you actually need.

**Results are capped at 100 by default.** When output ends with a line like
`-- showing 1-100 of 6645 symbols`, you are seeing a page, not the whole
answer. Narrow the query rather than raising the cap. To page deliberately use
`--offset 100`; `--limit 0` raises the cap to 10,000 rows and can emit megabytes, so avoid it
unless you are piping to a file.

**Use `trace` instead of chaining `callers` by hand.** `ENTRY` rows are the routes and
uncalled symbols the walk reached, each with its shortest chain down to your symbol; `UP n` /
`DOWN n` rows are every symbol reached at n hops (calls, routes, includes; inheritance is not
followed, unresolved calls are not guessed). A symbol at the depth limit was not expanded: raise
`--depth` if the chain stops short of an entry point.

For a heavily-called symbol, truncated `callers` output appends a
`-- top callers by volume:` summary. Read that instead of paging through tens of
thousands of rows — it answers "who depends on this" far faster.

## Reading the warnings

Two `// [cgm warning]` headers can precede `code` output. Neither is noise.

**Declared in N places.** The FQN exists in more than one file, typically
because the codebase carries IDE stub files that redeclare classes with empty
bodies. cgm shows the best-ranked candidate and names the others. If the body
looks suspiciously empty, you are probably looking at a stub — pin the real one:

```bash
.venv/bin/python cgm.py code "AddressManager" --file "modules/managers/AddressManager.php"
```

**Changed since indexing.** The file's hash no longer matches what was recorded,
so the stored line range may point at unrelated code. Treat the output as
untrustworthy and re-index before relying on it.

## Two kinds of "you can't look that up"

**`(external)`** on a target means it resolved correctly but is not in this index — a PHP
built-in (`DateTime`, `stdClass`, `Countable`) or code excluded at index time. Do not run
`code` on it; it will not be found. This also covers inherited members: a codebase may
declare `class Date extends DateTime`, so `Date` is indexed while `Date::getTimestamp`
is not. On a legacy monolith about 6% of PHP edges are external.

**`(unresolved: …)`** means the receiver's type could not be determined at all — dynamic
dispatch, a container lookup, an untypeable expression. cgm reports these rather than
guessing a target; on a legacy monolith about 9% of PHP edges (59% of ExtJS/JS edges). If you need the real target there, read the
source. Do not assume the graph is broken.

## Indexing

```bash
# First index, or a full rebuild
.venv/bin/python cgm.py index <project> <path-to-php-root>

# After editing a few files — reuses everything unchanged
.venv/bin/python cgm.py index <project> <path> --incremental

# Skip noise (repeatable; a .cgmignore in the project root also works)
.venv/bin/python cgm.py index <project> <path> --exclude vendor --exclude "*.stub.php"
```

Indexing is the only expensive operation and the only one that writes. It is not
exposed over MCP by design. Re-index after any substantial edit to the target
codebase, or `code` will start reporting stale line ranges.

## Never do this

- Do not run anything inside the target PHP project — no `composer`, no PHP
  execution, no static analysers. cgm is strictly read-only towards its target.
- Do not edit `~/.cgm/registry.json` by hand; use `index` and `remove`.
- Do not bind the dashboard to anything but `127.0.0.1`.

## Checking cgm itself

```bash
.venv/bin/python cgm.py selftest
```

Builds an index over bundled PHP and JS/TS/Vue fixtures, asserts every bundled check and prints `SELF-TEST PASSED: N/N`. Run it after any
change to `cgm.py`.
