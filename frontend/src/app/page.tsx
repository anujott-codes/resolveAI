import AuthForm from "./auth-form";

export default function Home() {
  return (
    <main className="mx-auto grid min-h-dvh w-full max-w-lg content-center gap-5 px-5 py-10 sm:px-8">
      <div className="flex items-center gap-2.5 text-lg font-semibold tracking-tight">
        <span aria-hidden="true" className="brand-mark" />
        ResolveAI
      </div>
      <AuthForm />
    </main>
  );
}
