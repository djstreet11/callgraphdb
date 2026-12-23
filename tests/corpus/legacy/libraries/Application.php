<?php
class Application {
    /** @var Db */
    protected static $db;

    static function init() {
        self::$db = new Db(Config::DSN);
        Kernel::init();
        $form = FormRegistry::create($_POST['form']);
        $form->handleRequest($_POST['event'], $_POST);
    }

    /** @return Db */
    static function db() {
        return self::$db;
    }
}
