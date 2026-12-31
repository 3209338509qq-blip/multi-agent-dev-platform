const paths = {
  truck: "M3 17V5h12v12H9m6 0V9h4l3 4v4h-2m-4 0h-2M4 17H3M8 18a2 2 0 1 1-4 0 2 2 0 0 1 4 0Zm12 0a2 2 0 1 1-4 0 2 2 0 0 1 4 0ZM6 10h6M9 7v6",
  train: "M5 15V6a3 3 0 0 1 3-3h8a3 3 0 0 1 3 3v9a3 3 0 0 1-3 3H8a3 3 0 0 1-3-3Zm0-5h14M12 3v7M8 14h1m6 0h1M8 18l-3 4m11-4 3 4M7 20h10",
  ticket: "M2 5h20v5a2 2 0 0 0 0 4v5H2v-5a2 2 0 0 0 0-4z M15 5v2m0 4v2m0 4v2 M6 12h5",
  camera: "M3 6.5h4L9 3h6l2 3.5h4a1 1 0 0 1 1 1V19a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V7.5a1 1 0 0 1 1-1Z M16 13a4 4 0 1 1-8 0 4 4 0 0 1 8 0 M18.5 9.5h.5",
  search: "M20 20l-4.5-4.5 M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0",
  plus: "M5 12h14M12 5v14",
  download: "M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
  close: "M6 6l12 12M6 18L18 6",
  grid: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  list: "M3 5h2m4 0h12M3 12h2m4 0h12M3 19h2m4 0h12",
  arrow: "M4 12h16m-6-6 6 6-6 6",
  refresh: "M20 10a8 8 0 1 0-.75 6M20 4v6h-6",
  layers: "m12 3 10 5-10 5L2 8z M2 12l10 5 10-5 M2 16l10 5 10-5",
  running: "M2 12h5l3-8 4 16 3-8h5",
  delivered: "M7 12l3 3 7-7M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0",
  warning: "M12 8v5m0 3v.1M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0",
  folder: "M2 6a2 2 0 0 1 2-2h5l3 3h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2zM2 10h20",
  theme: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 3v18m3-16v14m3-12v10",
  book: "M12 6C9 4 6 4 2 5v14c4-1 7-1 10 1 3-2 6-2 10-1V5c-4-1-7-1-10 1v14",
  wallet: "M20 7H5a2 2 0 0 1 0-4h13v4M3 5v14a2 2 0 0 0 2 2h15V7M21 11h-5a3 3 0 0 0 0 6h5z",
  board: "M3 4h18v16H3z M8 8v7m4-7v3m4-3v9",
  box: "M12 2 2 7v10l10 5 10-5V7zM2 7l10 5 10-5M12 12v10M7 4.5l10 5",
};

export default function Icon({ name, size = 17 }: { name: keyof typeof paths; size?: number }) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none"
    stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
    <path d={paths[name]} />
  </svg>;
}
