import { redirect } from '@sveltejs/kit';
import type { PageLoad } from './$types';

// A course's study material lives on the course page's Artifacts tab; this
// address only keeps old links working.
export const load: PageLoad = ({ params }) => {
  redirect(307, `/courses/${params.id}?tab=artifacts`);
};
