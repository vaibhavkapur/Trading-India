package web

import "embed"

//go:embed index.html style.css blotter.js vendor/*.js
var Assets embed.FS
