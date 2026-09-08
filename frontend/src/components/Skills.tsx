/**
 * The repertoire, by family.
 *
 * Split on the comma the profile uses, so each technology is its own chip: the
 * point of this page is that a reader can check whether something is in the
 * profile, and scanning a comma-separated paragraph is not checking.
 */
import type { ProfileOverview } from '../api/client';

export function Skills({ profile }: { profile: ProfileOverview }) {
  const families = Object.entries(profile.skills);
  const total = families.reduce((sum, [, items]) => sum + items.split(',').length, 0);

  return (
    <div className="grid">
      <section className="card">
        <div className="stat-row">
          <div className="stat">
            <b>{families.length}</b>
            <span>famílias</span>
          </div>
          <div className="stat">
            <b>{total}</b>
            <span>tecnologias</span>
          </div>
        </div>
        <p className="faint" style={{ marginTop: 12 }}>
          O modelo escolhe e reordena a partir desta lista. O que não estiver aqui, ele não pode
          acrescentar — e cada geração é conferida contra ela.
        </p>
      </section>

      <div className="grid two">
        {families.map(([family, items]) => (
          <section className="card" key={family}>
            <h2>{family}</h2>
            <div className="chips" style={{ marginTop: 12 }}>
              {items
                .split(',')
                .map((item) => item.trim())
                .filter(Boolean)
                .map((item) => (
                  <span className="chip accent" key={item}>
                    {item}
                  </span>
                ))}
            </div>
          </section>
        ))}
      </div>
    </div>
  );
}
