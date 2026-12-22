// llmproof's reader for Go: it parses the Go files named on its command line with the standard
// library's go/parser and writes, as JSON, each file's package and the functions it declares: name,
// receiver, type parameters, parameters, results and lines. It only reads; it runs nothing it reads.
// Usage: goparse OUT FILE... (OUT, a file, not its output: a big package's JSON is more than a run's
// output keeps).
package main

import (
	"bytes"
	"encoding/json"
	"go/ast"
	"go/parser"
	"go/printer"
	"go/token"
	"os"
)

type field struct {
	Name string `json:"name"`
	Type string `json:"type"`
}

type function struct {
	Name     string  `json:"name"`
	Receiver string  `json:"receiver"`
	Generic  bool    `json:"generic"`
	Variadic bool    `json:"variadic"`
	Params   []field `json:"params"`
	Results  []field `json:"results"`
	Start    int     `json:"start"`
	End      int     `json:"end"`
}

type file struct {
	Package   string     `json:"package"`
	Functions []function `json:"functions"`
	Error     string     `json:"error,omitempty"`
}

func source(fset *token.FileSet, node ast.Node) string {
	var buf bytes.Buffer
	if err := printer.Fprint(&buf, fset, node); err != nil {
		return ""
	}
	return buf.String()
}

func fields(fset *token.FileSet, list *ast.FieldList) []field {
	out := []field{}
	if list == nil {
		return out
	}
	for _, f := range list.List {
		kind := source(fset, f.Type)
		if len(f.Names) == 0 {
			out = append(out, field{"", kind})
		}
		for _, name := range f.Names {
			out = append(out, field{name.Name, kind})
		}
	}
	return out
}

func main() {
	if len(os.Args) < 2 {
		os.Exit(2)
	}
	out := map[string]file{}
	for _, path := range os.Args[2:] {
		fset := token.NewFileSet()
		parsed, err := parser.ParseFile(fset, path, nil, parser.SkipObjectResolution)
		if err != nil {
			out[path] = file{Error: err.Error()}
			continue
		}
		found := file{Package: parsed.Name.Name, Functions: []function{}}
		for _, decl := range parsed.Decls {
			fn, ok := decl.(*ast.FuncDecl)
			if !ok {
				continue
			}
			item := function{
				Name:    fn.Name.Name,
				Generic: fn.Type.TypeParams != nil && len(fn.Type.TypeParams.List) > 0,
				Params:  fields(fset, fn.Type.Params),
				Results: fields(fset, fn.Type.Results),
				Start:   fset.Position(fn.Pos()).Line,
				End:     fset.Position(fn.End()).Line,
			}
			if fn.Recv != nil && len(fn.Recv.List) > 0 {
				item.Receiver = source(fset, fn.Recv.List[0].Type)
			}
			if list := fn.Type.Params.List; len(list) > 0 {
				_, item.Variadic = list[len(list)-1].Type.(*ast.Ellipsis)
			}
			found.Functions = append(found.Functions, item)
		}
		out[path] = found
	}
	data, err := json.Marshal(out)
	if err == nil {
		err = os.WriteFile(os.Args[1], data, 0o600)
	}
	if err != nil {
		os.Stderr.WriteString(err.Error() + "\n")
		os.Exit(1)
	}
}
