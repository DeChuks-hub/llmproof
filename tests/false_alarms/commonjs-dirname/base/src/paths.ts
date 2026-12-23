import * as path from 'node:path';

export function joinAll(parts: string[]): string {
  return path.join(...parts);
}
