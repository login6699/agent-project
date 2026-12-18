export const apiUrl = import.meta.env.VITE_API_URL ?? (
  import.meta.env.DEV ? "http://localhost:2024" : "http://localhost:8123"
);
