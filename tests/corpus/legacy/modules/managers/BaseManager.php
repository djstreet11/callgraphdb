<?php
abstract class BaseManager {
    protected $table;
    function findById($id) {
        return Application::db()->query("SELECT * FROM {$this->table} WHERE id = ?", array($id))->first();
    }
    abstract function getRef($id);
}
