"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/lib/auth";

export default function HomePage() {
  const { session, ready } = useAuth();
  const router = useRouter();

  useEffect(() => {
    if (!ready) return;
    if (!session) {
      router.replace("/login");
      return;
    }
    if (session.role === "student") {
      router.replace("/track");
      return;
    }
    router.replace("/dashboard");
  }, [ready, session, router]);

  return (
    <main className="min-h-screen flex items-center justify-center p-6 bg-slate-100">
      <div className="bg-white border border-slate-200 rounded-xl px-6 py-5 shadow-sm text-sm text-slate-600">
        Loading HackFusion portal session...
      </div>
    </main>
  );
}
