<?php
// Front controller of a legacy monolith: everything is reached through includes.
require_once 'libraries/Application.php';
require_once 'libraries/Db.php';
include 'modules/functions.php';
$page = isset($_GET['page']) ? $_GET['page'] : 'home';
include 'pages/' . $page . '.php';
Application::init();
