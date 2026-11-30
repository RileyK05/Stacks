<script lang="ts">
  import { page } from '$app/state';
</script>

<main class="flex min-h-screen items-center justify-center bg-bg px-6">
  <div class="max-w-md text-center">
    <h1 class="font-display text-2xl font-semibold text-fg">
      {page.status === 404 ? 'Page not found' : 'Something went wrong'}
    </h1>
    <p class="mt-3 text-sm text-muted">{page.error?.message}</p>
    <a class="mt-6 inline-block text-sm font-medium text-accent-text hover:underline" href="/">My courses</a>
  </div>
</main>
