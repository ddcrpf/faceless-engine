export default function Login() {
  return (
    <div className="desk-login min-h-screen px-5 py-12 sm:px-8">
      <div className="mx-auto flex min-h-[calc(100vh-6rem)] max-w-5xl flex-col justify-center">
        <p className="font-mono text-[11px] uppercase tracking-[0.16em] text-outline">
          Faceless Engine · Private beta
        </p>
        <h1 className="font-display mt-6 max-w-2xl text-5xl leading-[0.96] text-ink sm:text-6xl">
          A production desk for invited creators.
        </h1>
        <p className="mt-7 max-w-xl text-sm leading-7 text-on-surface-variant">
          Review scripts, voice, and rendered video before production spends or publishes.
          Access is by invitation only; the browser never handles your Google credentials.
        </p>
        <div className="mt-10 flex flex-wrap items-center gap-4">
          <a
            href="/api/auth/google/start"
            className="desk-primary-action inline-flex items-center justify-center px-5 py-3 text-sm font-medium"
          >
            Continue with Google
          </a>
          <span className="font-mono text-[11px] uppercase tracking-[0.12em] text-outline">
            Secure session cookie · Same origin
          </span>
        </div>
        <div className="mt-16 grid max-w-4xl gap-8 border-t border-outline-variant pt-8 sm:grid-cols-3">
          <p className="text-sm leading-6 text-on-surface-variant">
            Every channel and connected account stays visible around decisions that can publish.
          </p>
          <p className="text-sm leading-6 text-on-surface-variant">
            Estimates, media review, and approval states are shown before expensive work continues.
          </p>
          <p className="text-sm leading-6 text-on-surface-variant">
            There is no public sign-up and no password stored or submitted from this page.
          </p>
        </div>
      </div>
    </div>
  )
}
