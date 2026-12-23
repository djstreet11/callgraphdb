<?php
namespace App\Providers;

use App\Contracts\Publisher;
use App\Services\PostService;
use Illuminate\Support\ServiceProvider;

class AppServiceProvider extends ServiceProvider
{
    public function register(): void
    {
        $this->app->singleton(Publisher::class, PostService::class);
    }
}
