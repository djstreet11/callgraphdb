<?php
namespace App\Contracts;

use App\Models\Post;

interface Publisher
{
    public function publish(Post $post): void;
}
