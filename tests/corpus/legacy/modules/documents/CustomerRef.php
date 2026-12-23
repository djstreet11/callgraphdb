<?php
class CustomerRef {
    private $id;
    function __construct($id) { $this->id = $id; }
    function getObject() { return new CustomerObject(); }
}
class CustomerObject {
    function write() {}
}
