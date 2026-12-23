<?php
class OrderRef {
    private $id;
    function __construct($id) { $this->id = $id; }
    function getObject() { return new OrderObject($this->id); }
}
class OrderObject {
    public $status;
    function __construct($id) {}
    /** @return OrderLine[] */
    function lines() { return array(); }
    function write() { log_event('order.write', array()); }
}
class OrderLine {
    function amount() { return 0; }
}
