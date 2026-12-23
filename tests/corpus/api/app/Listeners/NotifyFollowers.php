<?php
namespace App\Listeners;

use App\Events\PostPublished;

class NotifyFollowers
{
    public function handle(PostPublished $event): void
    {
        foreach ($event->post->author->followers as $follower) {
            $follower->save();
        }
    }
}
