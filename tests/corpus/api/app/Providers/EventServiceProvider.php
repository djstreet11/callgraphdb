<?php
namespace App\Providers;

use App\Events\PostPublished;
use App\Listeners\NotifyFollowers;
use Illuminate\Support\ServiceProvider;

class EventServiceProvider extends ServiceProvider
{
    protected $listen = [
        PostPublished::class => [NotifyFollowers::class],
    ];
}
