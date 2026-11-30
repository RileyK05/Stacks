import { ApiError } from '@stacks/api-client/errors';
import { describeLimit, type Limit } from './limits';

/** A failed request, said for the page: a plan limit when it is one. */
export interface Problem {
  limit: Limit | null;
  message: string;
}

export function problemFrom(error: unknown): Problem {
  if (error instanceof ApiError) {
    return { limit: describeLimit({ status: error.status, message: error.message }), message: error.message };
  }
  return { limit: null, message: error instanceof Error ? error.message : String(error) };
}

export function status(error: unknown): number {
  return error instanceof ApiError ? error.status : 0;
}
