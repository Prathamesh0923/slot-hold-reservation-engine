import "./globals.css";

export const metadata = { title: "Slot Hold", description: "Resource reservation timeline" };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
