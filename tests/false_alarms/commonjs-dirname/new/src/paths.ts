import * as path from 'node:path';

export function joinAll(parts: string[]): string {
  return path.join(...parts);
}

export function template(name: string): string {
  return path.join(__dirname, 'templates', name + '.html');
}
