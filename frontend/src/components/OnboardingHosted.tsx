import type { HostedLine } from "../api/gate";
import { HOSTED_TITLE, hostedPolicy, hostedRoute, NO_HOSTED } from "../copy/onboarding";

interface OnboardingHostedProps {
  hosted: readonly HostedLine[];
}

/**
 * The roles that leave the machine, under the model panel, worded as on the gate page:
 * `ROLE → provider · model — data policy`, or `none — everything runs locally`.
 */
export function OnboardingHosted({ hosted }: OnboardingHostedProps) {
  return (
    <div className="mt-4">
      <h4 className="font-mono text-section-label text-text-annotation uppercase">
        {HOSTED_TITLE}
      </h4>
      {hosted.length === 0 ? (
        <p className="mt-1 font-mono text-masthead-meta text-text-primary">{NO_HOSTED}</p>
      ) : (
        <ul className="mt-1 font-mono text-masthead-meta text-text-primary">
          {hosted.map((line, index) => (
            <li key={`${index}-${line.role}-${line.provider}-${line.endpoint ?? ""}-${line.model}`}>
              <strong>{hostedRoute(line)}</strong>
              {hostedPolicy(line)}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
