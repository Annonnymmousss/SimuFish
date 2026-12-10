import type { Metadata } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import { Toaster } from "@/components/ui/sonner";
import { TopBar } from "@/features/shell/top-bar";
import { Providers } from "./providers";
import "./globals.css";

// shadcn's theme reads `--font-sans`, so the font loader defines exactly that variable.
const geistSans = Geist({ variable: "--font-sans", subsets: ["latin"] });
const geistMono = Geist_Mono({ variable: "--font-geist-mono", subsets: ["latin"] });

export const metadata: Metadata = {
  title: "SimuFish",
  description: "Multi-agent scenario simulator with a persistent memory layer",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    // next-themes sets the class on <html> before hydration.
    <html
      lang="en"
      suppressHydrationWarning
      className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}
    >
      <body className="bg-background text-foreground min-h-full">
        <Providers>
          <div className="flex min-h-screen flex-col">
            <TopBar />
            <main className="mx-auto w-full max-w-7xl flex-1 px-6 py-10">{children}</main>
            <footer className="border-t">
              <div className="eyebrow mx-auto flex h-10 w-full max-w-7xl items-center justify-between px-6">
                <span>SimuFish · multi-agent scenario simulator</span>
                <span>Memory-first agents</span>
              </div>
            </footer>
          </div>
          <Toaster />
        </Providers>
      </body>
    </html>
  );
}
