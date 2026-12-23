@extends('layouts.app')

@section('content')
    <h1>{{ $user->name }}</h1>
    @foreach ($posts as $post)
        <article>
            <a href="{{ route('posts.publish', $post->id) }}">{{ $post->excerpt }}</a>
            @can('publish', $post)
                <span>{{ $post->author->name }}</span>
            @endcan
        </article>
    @endforeach
@endsection
