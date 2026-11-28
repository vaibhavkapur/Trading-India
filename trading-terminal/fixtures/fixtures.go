package fixtures

import "embed"

// FS embeds versioned synthetic Indian-market fixtures so offline builds and tests need zero external files or network.
//
//go:embed v1/*.json
var FS embed.FS
