export interface RecentCourse {
  id: string;
  name: string;
  visitedAt: number;
}

const STORAGE_KEY = 'stacks.recent-courses';
const MAX_RECENT = 5;

function read(): RecentCourse[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    const parsed = raw ? (JSON.parse(raw) as unknown) : [];
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter(
        (item): item is RecentCourse =>
          typeof item === 'object' &&
          item !== null &&
          typeof (item as RecentCourse).id === 'string' &&
          typeof (item as RecentCourse).name === 'string' &&
          typeof (item as RecentCourse).visitedAt === 'number'
      )
      .slice(0, MAX_RECENT);
  } catch {
    return [];
  }
}

class RecentCourses {
  items = $state<RecentCourse[]>(read());

  remember(id: string, name: string): void {
    const next: RecentCourse[] = [
      { id, name, visitedAt: Date.now() },
      ...this.items.filter((item) => item.id !== id)
    ].slice(0, MAX_RECENT);
    this.items = next;
    this.save();
  }

  rename(id: string, name: string): void {
    if (!this.items.some((item) => item.id === id && item.name !== name)) return;
    this.items = this.items.map((item) => (item.id === id ? { ...item, name } : item));
    this.save();
  }

  forget(id: string): void {
    this.items = this.items.filter((item) => item.id !== id);
    this.save();
  }

  private save(): void {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(this.items));
    } catch {
      // Private window: recents just do not persist.
    }
  }
}

export const recentCourses = new RecentCourses();
