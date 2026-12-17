package store

type Store struct {
	name string
}

func NewStore() *Store {
	return &Store{}
}

func (s *Store) Get(key string) string {
	return key
}
