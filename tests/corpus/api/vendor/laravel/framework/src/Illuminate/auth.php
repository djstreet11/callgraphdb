<?php
namespace Illuminate\Contracts\Auth;
interface StatefulGuard extends Guard { public function logout(); }

namespace Illuminate\Http;
class Request {
    /** @return mixed */
    public function user($guard = null) {}
}

namespace Illuminate\Support\Facades;
class Auth extends Facade {
    protected static function getFacadeAccessor() { return 'auth'; }
}
