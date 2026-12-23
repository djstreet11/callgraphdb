<?php
namespace Illuminate\Database\Query;
class Builder {
    /** @return $this */
    public function select($c) { return $this; }
    public function count() { return 0; }
    /** @return $this */
    public function dynamicWhere($method, $parameters) { return $this; }
}
namespace Illuminate\Support;
/** @template TValue */
class Collection {
    public function sum($k) {}
    /** @return static */
    public function filter() {}
    /** @return TValue|null */
    public function last() {}
    /** @return static */
    public function map($c) {}
    /** @return static */
    public function keys() {}
}
class Carbon {
    public function addDay(): static {}
    /** @return mixed|\Illuminate\Support\Carbon */
    public function get($k) {}
}
namespace Illuminate\Database\Eloquent;
/** @mixin \Illuminate\Database\Query\Builder */
class Builder {
    /** @return $this */
    public function where($c) { return $this; }
    /** @return \Illuminate\Database\Eloquent\Collection|static[] */
    public function get() {}
    /** @return \Illuminate\Database\Eloquent\Model|static|null */
    public function first() {}
    public function find($id) {}
    public function __call($m, $a) {}
}
class Collection extends \Illuminate\Support\Collection {}
abstract class Model {
    /** @return \Illuminate\Database\Eloquent\Builder */
    public static function query() {}
    /** @return \Illuminate\Database\Eloquent\Collection<int, static> */
    public static function all() {}
    public function save() {}
    /** @return \Illuminate\Database\Eloquent\Relations\HasMany */
    public function hasMany($related) {}
    public function belongsTo($related) {}
    public function __call($m, $a) {}
    public static function __callStatic($m, $a) {}
}
namespace Illuminate\Database\Eloquent\Relations;
abstract class Relation { public function getResults() {} }
class HasMany extends Relation { public function create(array $a) {} }
class BelongsTo extends Relation { public function associate($m) {} }
namespace Illuminate\Database\Query;
class JoinClause extends Builder { public function on($a) {} }
namespace Illuminate\Database\Eloquent;
trait SoftDeletes { public function restore() {} }
class SoftDeletingScope { protected function addWithTrashed($builder) {} }
