export function label(name: string): string {
  return name.trim();
}

export async function camera(side: string): Promise<MediaStream> {
  return navigator.mediaDevices.getUserMedia({ video: { facingMode: side } });
}

export async function copy(text: string): Promise<boolean> {
  await navigator.clipboard.writeText(text);
  return true;
}
