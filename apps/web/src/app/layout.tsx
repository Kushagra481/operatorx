import type { Metadata } from "next";
import { GeistMono } from "geist/font/mono";
import { GeistSans } from "geist/font/sans";
import "./globals.css";

export const metadata: Metadata = {
  title: "OperatorX",
  description: "Watch, steer and approve an autonomous browser agent.",
};

/** Runs before first paint so that the page never flashes in the wrong theme. */
const THEME = `document.documentElement.dataset.theme = localStorage.getItem("operatorx.theme")
  ?? (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")`;

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${GeistSans.variable} ${GeistMono.variable}`} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME }} />
      </head>
      <body className="font-sans antialiased">{children}</body>
    </html>
  );
}
