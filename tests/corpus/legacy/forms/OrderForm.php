<?php
class OrderForm extends ExtJSForm {
    function onSave($data) {
        $manager = new OrdersManager();
        $manager->markPaid($data['id']);
        return array('ok' => true);
    }
    function onTotal($data) {
        $manager = new OrdersManager();
        return $manager->totalOf($data['id']);
    }
}
