// The local CLI runs its fixed operations through the already-open account.
#pragma once

#include "app/agent_cli/catalog.h"

namespace slack {
class SlackBackend;
}

namespace agent_cli {

// Enter on the UI loop after resolving this exact team. The request is copied.
// requestActive and done run only on that loop. An expired request cannot start
// a further Slack call. The caller owns the lifetime of its response channel.
void runLive(
    slack::SlackBackend             &backend,
    std::string_view                 exactTeam,
    json::Value                      request,
    std::function<void(Result)>      done,
    std::function<bool()>            requestActive  = {},
    std::function<bool(json::Value)> fileAllowed    = {},
    OpenAttachment                   openAttachment = {}
);

} // namespace agent_cli
