<?php
class CustomersManager extends BaseManager {
    protected $table = 'customers';
    function getRef($id) { return new CustomerRef($id); }
}
