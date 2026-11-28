/** Display helpers. Money stays an integer number of paise until it is text. */

/** `24505000` -> `₹2,45,050.00` (Indian digit grouping). */
export function formatInr(paise: number | null | undefined): string {
  if (paise === null || paise === undefined) return "unknown";
  if (!Number.isSafeInteger(paise)) return "not representable";
  const negative = paise < 0;
  const absolute = Math.abs(paise);
  const rupees = String(Math.trunc(absolute / 100));
  const fraction = String(absolute % 100).padStart(2, "0");
  const lastThree = rupees.slice(-3);
  const rest = rupees.slice(0, -3);
  const grouped = rest ? `${rest.replace(/\B(?=(\d{2})+(?!\d))/g, ",")},${lastThree}` : lastThree;
  return `${negative ? "-" : ""}₹${grouped}.${fraction}`;
}

const IST = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Kolkata",
  day: "2-digit",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

/** RFC 3339 UTC -> `27 Nov 2026, 10:35:00 IST`. Session rules are in IST, so times are shown in it. */
export function formatIst(timestamp: string | null | undefined): string {
  if (!timestamp) return "unknown";
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return "invalid time";
  return `${IST.format(date)} IST`;
}

/** `sha256:8d436a59…a1b2` for places where the full hash is shown elsewhere. */
export function shortHash(hash: string): string {
  return hash.length > 30 ? `${hash.slice(0, 19)}…${hash.slice(-6)}` : hash;
}
