import { useEffect, useState } from "react";
import { Link } from "react-router";
import { apiClient } from "../api/client";
import styles from "./HowItWorksPage.module.css";

interface SetupState {
  tmdbKey: boolean;
  source: boolean;
  preset: boolean;
  slot: boolean;
}

interface Step {
  done: boolean | null;
  label: string;
  to: string;
  linkText: string;
}

const FLOW = [
  { title: "Your taste", text: "what you watch, rate and skip" },
  { title: "Your prompt", text: "“slow-burn 90s Korean thrillers”" },
  { title: "The recipe", text: "rules, a feel, titles it's like" },
  { title: "The pool", text: "every title that could fit" },
  { title: "Your catalog", text: "the best picks, in your app" },
];

export function HowItWorksPage() {
  const [setup, setSetup] = useState<SetupState | null>(null);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const [settings, sources, presets, slots] = await Promise.all([
        apiClient.GET("/api/settings"),
        apiClient.GET("/api/sources"),
        apiClient.GET("/api/presets"),
        apiClient.GET("/api/slots"),
      ]);
      if (cancelled) return;
      setSetup({
        tmdbKey: Boolean(settings.data?.keys.tmdb?.configured),
        source: (sources.data?.sources.length ?? 0) > 0,
        preset: (presets.data?.presets.length ?? 0) > 0,
        slot: (slots.data?.slots ?? []).some((s) => s.preset_id !== null),
      });
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const steps: Step[] = [
    {
      done: setup?.tmdbKey ?? false,
      label: "Save a TMDB key",
      to: "/settings",
      linkText: "Settings",
    },
    {
      done: setup?.source ?? false,
      label: "Add a source of your taste",
      to: "/sources",
      linkText: "Taste Sources",
    },
    {
      done: setup?.preset ?? false,
      label: "Create a catalog preset",
      to: "/catalogs",
      linkText: "Catalogs",
    },
    {
      done: setup?.slot ?? false,
      label: "Put a preset in a catalog slot",
      to: "/catalogs",
      linkText: "Catalogs",
    },
    {
      // Curio can't see your addon app, so this one has no check.
      done: null,
      label: "Add your addon URL to Stremio or Nuvio",
      to: "/settings",
      linkText: "Settings",
    },
  ];
  const checkable = steps.filter((s) => s.done !== null);
  const doneCount = checkable.filter((s) => s.done).length;

  return (
    <div className={styles.page}>
      <section className={styles.hero}>
        <h2>How Curio works</h2>
        <p>
          Curio fills six catalogs in your addon app with titles picked for{" "}
          <em>you</em>. You say what each catalog should be. Curio does the
          searching, and keeps it fresh.
        </p>
      </section>

      <ol className={styles.flow} aria-label="From your taste to your catalog">
        {FLOW.map((step, i) => (
          <li key={step.title} className={styles.flowStep}>
            <span className={styles.flowNumber}>{i + 1}</span>
            <strong>{step.title}</strong>
            <span>{step.text}</span>
          </li>
        ))}
      </ol>

      <section className={`card ${styles.setup}`} aria-label="Get set up">
        <div className={styles.setupHeader}>
          <h2>Get set up</h2>
          {setup && (
            <span
              className={
                doneCount === checkable.length
                  ? "badge badge-ok"
                  : "badge badge-accent"
              }
            >
              {doneCount} of {checkable.length} done
            </span>
          )}
        </div>
        <ul className={styles.checklist}>
          {steps.map((step) => (
            <li
              key={step.label}
              className={step.done ? styles.stepDone : undefined}
            >
              <span className={styles.check} aria-hidden="true">
                {step.done ? "✓" : step.done === null ? "•" : ""}
              </span>
              <span className={styles.stepLabel}>
                {step.label}
                {step.done && <span className="sr-only"> (done)</span>}
              </span>
              <Link to={step.to}>{step.linkText}</Link>
            </li>
          ))}
        </ul>
      </section>

      <div className={styles.sections}>
        <section className={styles.section}>
          <h3>Your taste</h3>
          <p>
            Sources tell Curio what you watch and how you rate it. Each gets a
            role: <strong>My history</strong> for your own watching,{" "}
            <strong>Inspiration</strong> for people whose taste you trust, and{" "}
            <strong>Pick list</strong> for lists Curio may recommend from
            directly. Low ratings and “Not for me” count too: they push similar
            titles away.
          </p>
        </section>

        <section className={styles.section}>
          <h3>Presets and prompts</h3>
          <p>
            A catalog preset is the brief for one catalog: movies or series, a
            name, and an optional prompt like “cozy autumn mysteries, nothing
            after 2010”. Leave the prompt blank and the catalog simply follows
            your taste.
          </p>
        </section>

        <section className={styles.section}>
          <h3>How Curio read your prompt</h3>
          <p>
            Your LLM reads the prompt once and turns it into a recipe: rules
            every title must pass (<em>Only</em>, <em>Never</em>), a{" "}
            <em>Feel</em> to match, and titles it should be <em>Like</em>. You
            see it next to each preset and can fix anything it got wrong.
          </p>
        </section>

        <section className={styles.section}>
          <h3>Picking the titles</h3>
          <p>
            Curio gathers a pool from TMDB searches built from the recipe,
            recommendations based on your favourites, your Pick lists and your
            Inspiration. It drops what you've seen or vetoed, checks the rules,
            and ranks the rest by how well they fit the prompt and your taste.
            As you watch, it refills. An optional agent will later use your LLM
            to dig further.
          </p>
        </section>

        <section className={styles.section}>
          <h3>Catalog slots</h3>
          <p>
            Your addon app shows six Curio catalogs: three for movies, three for
            series. Choose which preset fills each one, and swap it whenever you
            like.
          </p>
        </section>

        <section className={styles.section}>
          <h3>Keys</h3>
          <p>
            A free TMDB key is needed for everything. An LLM key (Gemini,
            OpenAI, Anthropic or OpenRouter) is needed only for prompts. Keys
            are stored encrypted, and only Curio's background workers can read
            them.
          </p>
        </section>
      </div>
    </div>
  );
}
