<?php
class Db {
    private $dsn;
    function __construct($dsn) { $this->dsn = $dsn; }
    function query($sql, $params = array()) { return new DbResult(array()); }
    function lastId() { return 0; }
}
class DbResult {
    private $rows;
    function __construct($rows) { $this->rows = $rows; }
    function fetchAll() { return $this->rows; }
    function first() { return $this->rows ? $this->rows[0] : null; }
}
