export async function rate(currency: string): Promise<number> {
  if (currency === 'USD') return 1;
  const response = await fetch('https://api.example.com/rates/' + currency);
  return (await response.json()).rate;
}
