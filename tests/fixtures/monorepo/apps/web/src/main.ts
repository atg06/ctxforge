import { renderButton } from "../../../packages/ui/src/button";
import { fetchUser } from "../../../packages/api-client/src/client";
export function mainPage(): string {
  return renderButton(fetchUser("1"));
}
