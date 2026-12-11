import { Link } from "react-router";

import { PageHeader, primaryButtonClass } from "../components/ui";

export function NotFoundPage() {
  return (
    <div className="py-16 text-center">
      <PageHeader title="Page not found" description="There is nothing at this address." />
      <Link to="/" className={primaryButtonClass}>
        Back to the overview
      </Link>
    </div>
  );
}
