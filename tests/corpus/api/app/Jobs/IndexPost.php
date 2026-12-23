<?php
namespace App\Jobs;

use App\Services\SearchClient;
use Illuminate\Foundation\Bus\Dispatchable;

class IndexPost
{
    use Dispatchable;

    public function __construct(private int $postId) {}

    public function handle(SearchClient $search): void
    {
        $search->index($this->postId, '');
    }
}
