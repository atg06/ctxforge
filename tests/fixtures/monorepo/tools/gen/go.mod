module example.com/acme/gen

go 1.21

require (
	example.com/acme/shared v0.0.0
	github.com/pkg/errors v0.9.1
)

replace example.com/acme/shared => ../shared
