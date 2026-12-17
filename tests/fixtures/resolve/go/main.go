package main

import (
	"fmt"

	"example.com/app/store"
)

type Server struct {
	st *store.Store
}

type Admin struct {
	Server
}

func (s *Server) Run() {
	s.st.Get("a")
	store.Helper()
	fmt.Println("x")
	s.Stop()
}

func (s *Server) Stop() {}

func (a *Admin) Reset(c *store.Cache) {
	a.Run()
	c.Put("k")
}

func main() {
	c := store.NewCache()
	c.Get("k")
	var st store.Store
	st.Get("s")
	srv := Server{}
	srv.Run()
}
