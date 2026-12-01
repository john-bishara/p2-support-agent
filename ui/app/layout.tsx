import type { Metadata } from "next";
import { Atkinson_Hyperlegible, Familjen_Grotesk } from "next/font/google";
import "./globals.css";

const body = Atkinson_Hyperlegible({ variable: "--font-body", subsets: ["latin"], weight: ["400", "700"] });
const head = Familjen_Grotesk({ variable: "--font-head", subsets: ["latin"], weight: ["500", "700"] });

export const metadata: Metadata = {
  title: "Support review — Beispiel Outdoor",
  description: "Guarded AI support drafts: every amount, date and order number checked against order data before a human approves.",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className={`${body.variable} ${head.variable} h-full antialiased`}>
      <body className="min-h-full">{children}</body>
    </html>
  );
}
