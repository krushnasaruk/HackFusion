import type { Metadata } from "next";
import { Instrument_Sans, Noto_Sans_Devanagari } from "next/font/google";
import { AuthProvider } from "@/lib/auth";
import "./globals.css";

const instrument = Instrument_Sans({
  subsets: ["latin"],
  variable: "--font-instrument",
  display: "swap",
});
const devanagari = Noto_Sans_Devanagari({
  subsets: ["devanagari"],
  variable: "--font-devanagari",
  display: "swap",
  preload: false,
});

export const metadata: Metadata = {
  title: "TakrarSetu | Nanded District Grievance Portal",
  description:
    "Report a civic problem in Nanded district in Marathi, Hindi or English and track it until it is fixed.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className={`${instrument.variable} ${devanagari.variable}`}>
      <body className="min-h-screen antialiased">
        <AuthProvider>{children}</AuthProvider>
      </body>
    </html>
  );
}
