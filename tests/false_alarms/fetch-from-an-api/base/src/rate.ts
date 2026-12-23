export async function rate(currency: string): Promise<number> {
  return currency === 'USD' ? 1 : 1.1;
}
