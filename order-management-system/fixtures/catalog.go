// Package fixtures embeds the pinned gateway v1 synthetic instrument contract.
package fixtures

import _ "embed"

//go:embed catalog.json
var Catalog []byte

//go:embed lifecycle.json
var Lifecycle []byte
