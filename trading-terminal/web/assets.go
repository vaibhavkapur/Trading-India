package web

import "embed"

// FS embeds the local React 18 UMD vendor bundles and static terminal UI assets for offline serving.
//
//go:embed static/* vendor/*
var FS embed.FS
