// Not a Go module of the flagship: adapter directories hold Go shim sources that are compiled inside a copied
// component tree. This file keeps `go build ./...` in the flagship from descending into them.
module iatp.invalid/adapters

go 1.27
