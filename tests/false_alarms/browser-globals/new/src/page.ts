export function clamp(n: number, low: number, high: number): number {
  return Math.min(high, Math.max(low, n));
}

export function setTitle(title: string): string {
  document.title = title;
  return title.toUpperCase();
}

export function remember(key: string, value: string): void {
  localStorage.setItem(key, value);
}
