<?php
namespace App\Http\Controllers;

use App\Contracts\Publisher;
use App\Models\Post;
use Illuminate\Http\Request;

class PostController extends Controller
{
    public function index(Request $request)
    {
        $posts = Post::query()->published()->get();
        return view('posts.index', ['posts' => $posts, 'user' => $request->user()]);
    }

    public function show(int $id)
    {
        return Post::query()->find($id);
    }

    public function publish(int $id, Publisher $publisher)
    {
        $post = Post::query()->find($id);
        $this->authorize('publish', $post);
        $publisher->publish($post);
        return redirect()->route('posts.index');
    }
}
