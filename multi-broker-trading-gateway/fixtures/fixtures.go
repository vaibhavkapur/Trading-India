// Package fixtures embeds versioned synthetic inputs for the offline demo.
package fixtures

import _ "embed"

//go:embed catalog.json
var Catalog []byte
