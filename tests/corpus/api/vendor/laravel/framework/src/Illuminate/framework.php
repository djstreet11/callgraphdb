<?php
namespace Illuminate\Container;
class Container {
    public function make($abstract) {}
    public function singleton($abstract, $concrete = null) {}
}

namespace Illuminate\Foundation;
use Illuminate\Container\Container;
class Application extends Container {
    public function runningInConsole() {}
    public function registerCoreContainerAliases() {
        foreach ([
            'app' => [self::class, \Illuminate\Contracts\Foundation\Application::class],
            'log' => [\Lx\LogManager::class, \Psr\Log\LoggerInterface::class],
            'events' => [\Lx\Dispatcher::class],
            'auth' => [\Illuminate\Auth\AuthManager::class, \Illuminate\Contracts\Auth\Factory::class],
        ] as $key => $aliases) {
            foreach ($aliases as $alias) { $this->alias($key, $alias); }
        }
    }
}

namespace Illuminate\Contracts\Auth;
interface Factory { public function guard($name = null); }
interface Guard { public function user(); }

namespace Illuminate\Auth;
/** @mixin \Illuminate\Contracts\Auth\Guard */
class AuthManager implements \Illuminate\Contracts\Auth\Factory {
    public function guard($name = null) {}
}

namespace Illuminate\Support\Facades;
class Facade {
    public static function defaultAliases() {
        return collect(['App' => App::class, 'Cache' => \Lx\CacheFacade::class]);
    }
}
class App extends Facade {
    protected static function getFacadeAccessor() { return 'app'; }
}

namespace Illuminate\Support;
class ServiceProvider {
    /** @var \Illuminate\Foundation\Application */
    protected $app;
}
