package main

import (
	"fmt"
	"example.com/demo/svc/util"
	alias "github.com/other/lib"
)

// Server handles requests.
type Server struct {
	Name string
}

// Handler is an interface.
type Handler interface {
	Handle(x int) error
}

type ID int

const Version = "1.0"

const (
	A = 1
	B = 2
)

// Start boots it.
func (s *Server) Start(port int) error {
	util.Helper()
	return nil
}

func main() {
	srv := &Server{}
	srv.Start(80)
	fmt.Println("x")
}
