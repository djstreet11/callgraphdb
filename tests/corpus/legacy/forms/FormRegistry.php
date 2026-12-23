<?php
class FormRegistry {
    static function create($name) {
        $class = $name . 'Form';
        return new $class();
    }
}
class Template {
    function __construct($name) {}
}
abstract class ExtJSForm {
    function getTemplate($name = null) {
        if (!$name) { $name = get_class($this); }
        return new Template($name);
    }
    function handleRequest($event, $data) {
        $h = 'on' . ucfirst($event);
        if (method_exists($this, $h)) { return $this->$h($data); }
        return null;
    }
}
