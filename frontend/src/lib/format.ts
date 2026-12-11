/** Every time is shown in London, where the daily report is made. */
const LONDON = "Europe/London";

const dateFormat = new Intl.DateTimeFormat("en-GB", {
  timeZone: LONDON,
  day: "numeric",
  month: "short",
  year: "numeric",
});
const dateTimeFormat = new Intl.DateTimeFormat("en-GB", {
  timeZone: LONDON,
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});
// A calendar day (YYYY-MM-DD) has no time zone: read and print it in UTC.
const dayFormat = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  day: "numeric",
  month: "short",
  year: "numeric",
});
const shortDayFormat = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  day: "numeric",
  month: "short",
});
const weekdayFormat = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", weekday: "long" });
const integerFormat = new Intl.NumberFormat("en-GB");

export const formatDate = (iso: string): string => dateFormat.format(new Date(iso));

export const formatDateTime = (iso: string | null | undefined): string =>
  iso ? dateTimeFormat.format(new Date(iso)) : "—";

const asDay = (day: string): Date => new Date(`${day}T12:00:00Z`);

export const formatDay = (day: string): string => dayFormat.format(asDay(day));

export const formatShortDay = (day: string): string => shortDayFormat.format(asDay(day));

export const weekday = (day: string): string => weekdayFormat.format(asDay(day));

export const integer = (value: number): string => integerFormat.format(value);

/** Dollars: cents for ordinary amounts, more digits for the fractions LLM calls cost. */
export function money(usd: number): string {
  if (usd === 0) return "$0.00";
  if (Math.abs(usd) < 0.01) return `$${usd.toFixed(4)}`;
  return `$${usd.toFixed(2)}`;
}

export function percent(value: number | null | undefined, digits = 0): string {
  return value === null || value === undefined ? "—" : `${(value * 100).toFixed(digits)}%`;
}

export function duration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 60) return `${seconds} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ${seconds % 60} s`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

export const kilobytes = (bytes: number): string => `${(bytes / 1024).toFixed(1)} kB`;
