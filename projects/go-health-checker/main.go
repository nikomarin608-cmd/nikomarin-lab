package main

import (
	"context"
	"fmt"
	"sync"
	"time"
)

type Result struct {
	Name string
	OK   bool
	Err  error
}

type Checker func(context.Context) error

func Run(ctx context.Context, checks map[string]Checker) []Result {
	var wg sync.WaitGroup
	out := make(chan Result, len(checks))
	for name, fn := range checks {
		wg.Add(1)
		go func(name string, fn Checker) {
			defer wg.Done()
			c, cancel := context.WithTimeout(ctx, 2*time.Second)
			defer cancel()
			err := fn(c)
			out <- Result{name, err == nil, err}
		}(name, fn)
	}
	wg.Wait()
	close(out)
	var res []Result
	for r := range out {
		res = append(res, r)
	}
	return res
}

func main() {
	res := Run(context.Background(), map[string]Checker{
		"self": func(context.Context) error { return nil },
	})
	fmt.Println(res)
}
