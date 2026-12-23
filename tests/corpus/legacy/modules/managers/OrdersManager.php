<?php
class OrdersManager extends BaseManager {
    protected $table = 'orders';

    function getRef($id) { return new OrderRef($id); }

    function markPaid($id) {
        $order = $this->getRef($id)->getObject();
        $order->status = 'paid';
        $order->write();
        log_event('order.paid', array('id' => $id));
        $handler = 'after' . ucfirst($order->status);
        $this->$handler($order);
    }

    function totalOf($id) {
        $sum = 0;
        foreach ($this->getRef($id)->getObject()->lines() as $line) {
            $sum += $line->amount();
        }
        return money($sum);
    }
}
