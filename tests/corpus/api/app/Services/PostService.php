<?php
namespace App\Services;

use App\Contracts\Publisher;
use App\Events\PostPublished;
use App\Jobs\IndexPost;
use App\Models\Post;
use App\Models\User;

class PostService implements Publisher
{
    public function __construct(private SearchClient $search) {}

    public function publish(Post $post): void
    {
        $post->publish();
        PostPublished::dispatch($post);
        IndexPost::dispatch($post->id);
        $this->search->index($post->id, $post->excerpt);
    }

    /** @return \Illuminate\Database\Eloquent\Collection<int, Post> */
    public function latestFor(User $user)
    {
        return $user->posts()->published()->get();
    }

    public function countFor(User $user): int
    {
        $total = 0;
        foreach ($this->latestFor($user) as $post) {
            $total += $post->author->followers->count();
        }
        return $total;
    }
}
