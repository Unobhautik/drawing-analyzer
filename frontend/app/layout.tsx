import type { Metadata } from "next";
import Link from "next/link";
import "./globals.css";
import Providers from "./providers";

export const metadata: Metadata = {
  title: "Drawing Analyzer",
  description: "Title blocks, parts lists and revision diffs from engineering drawings",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <header className="topbar">
          <Link href="/" className="brand">Drawing Analyzer</Link>
          <nav>
            <Link href="/">Drawings</Link>
            <Link href="/parts">Parts search</Link>
          </nav>
        </header>
        <Providers>
          <main>{children}</main>
        </Providers>
      </body>
    </html>
  );
}
