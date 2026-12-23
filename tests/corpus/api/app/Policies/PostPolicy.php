<?php
namespace App\Policies;

use App\Models\Post;
use App\Models\User;

class PostPolicy
{
    public function publish(User $user, Post $post): bool
    {
        return $post->author->id === $user->id;
    }
}
