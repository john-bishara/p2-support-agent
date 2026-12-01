// ROI hypothesis from the brief:
// monthly_saving_EUR = tickets_per_month × routine_share × minutes_saved_per_ticket / 60 × loaded_hourly_cost

export type RoiInputs = {
  ticketsPerMonth: number;
  routineShare: number; // 0..1
  minutesSavedPerTicket: number;
  loadedHourlyCost: number; // EUR
};

export const ROI_DEFAULTS: RoiInputs = {
  ticketsPerMonth: 1000,
  routineShare: 0.4,
  minutesSavedPerTicket: 4,
  loadedHourlyCost: 45,
};

function clean(n: number, min: number, max: number): number {
  if (!Number.isFinite(n)) return min;
  return Math.min(max, Math.max(min, n));
}

function unroundedHours(inputs: RoiInputs): number {
  const tickets = clean(inputs.ticketsPerMonth, 0, 10_000_000);
  const share = clean(inputs.routineShare, 0, 1);
  const minutes = clean(inputs.minutesSavedPerTicket, 0, 600);
  return (tickets * share * minutes) / 60;
}

export function monthlySaving(inputs: RoiInputs): number {
  const hourly = clean(inputs.loadedHourlyCost, 0, 10_000);
  return Math.round(unroundedHours(inputs) * hourly * 100) / 100;
}

export function hoursSaved(inputs: RoiInputs): number {
  return Math.round(unroundedHours(inputs) * 10) / 10;
}

export function formatEur(n: number): string {
  return new Intl.NumberFormat("de-DE", { style: "currency", currency: "EUR", maximumFractionDigits: 0 }).format(n);
}
