package store

type Cache struct{}

func NewCache() *Cache {
	return &Cache{}
}

func (c *Cache) Get(key string) string {
	return key
}

func (c *Cache) Put(key string) {}

func Helper() int {
	return 1
}
