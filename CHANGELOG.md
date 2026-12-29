# Changelog

## Unreleased

- **A change with more than twenty findings says what it left out.** One run proves twenty, and llmproof dropped the
  rest without a word: for good in JavaScript and Go, and in Python until a second run that nothing asked for. A note
  names their functions now, and in Python the next run goes on with them. `--max-findings N`, which the help of
  `--budget` named before there was one, sets how many. And a finding whose test proves nothing no longer takes the
  place of one that can be proven: twenty such made a change HELD that broke other functions.
- **A call that ends by itself just after its time spoils nothing.** `text * 1000000000` can hold Python for some
  seconds and then end, just as llmproof is ending the run it is in. Both then wrote what the run had found, into one
  file, and llmproof said that it "could not import" code that imports well. What comes after such a call waits now,
  until the run is gone. A run also saves what it found ten times as fast, and goes on where Windows refuses a save
  because a virus scanner reads the file.
- **A function that loops over a number you hand it is tried on all but the huge ones.** `for day in range(days)` runs
  for minutes when `days` is 2147483647, and each such call ends the process it is in. After four of them llmproof
  left out every other input, and did the same again on the old version: of up to 200 inputs it tried 11 to 23. After
  one call that never ended it tries the inputs that hold the least first now, after a second it leaves out those that
  hold as much, and it asks the old version only what can be compared. In six changes to such functions it tries 55 to
  162 inputs, and takes 11 to 31 seconds where 0.2.0 took 26 to 40. A law that broke is asked no more once its calls
  are slow, or of a big result. And where a function's calls are so slow that its time ran out, a note says on how
  many of its inputs it was tried, which nothing said before.
- **An error counts by what it holds, too.** llmproof went by an error's class alone, so `raise ApiError(404, "no such
  item")` that became `ApiError(400, ...)` was held, in Python and in JavaScript. It reads what the code that catches
  an error finds in it: its `status`, its `code`, the name of a field, a list of what was wrong. The test asserts what
  changed, `assert caught.value.status == 404`, or in JavaScript expects `{ name: "ApiError", status: 404 }`. An
  error's words are for people, so another message is still no change, and neither is one attribute more. Of 9 such
  breaks in Python 0.2.0 proved 4, and of 5 in JavaScript none. All 14 are proven now, while the 9 correct changes
  beside them are held.
- **A function that makes up an id, reads the clock or draws at random is compared, but for that.** llmproof skipped
  it: "it gives different results for the same input". So an order whose `count` was lost beside its new `id` went
  unseen, and so did a time in another format or a code one letter short. It calls each version again with the same
  inputs now, puts aside the places at which like calls differ, and compares the rest. Of such a place itself it
  compares what every call has alike: its type, its length and what it looks like. The test asserts just that, `assert
  order('hello', 3)['count'] == 3` or `assert len(code(6)) == 6`, and a note names the places. Of 10 such breaks 0.2.0
  proved 1, and 9 are proven now, while the 6 correct rewrites beside them are held. A function that gives nothing but
  chance is still skipped.
- **A list that says nothing of what it holds is a plain one.** Of `def joined(lst, sep)`, which leaves out what is
  empty and joins the rest, llmproof knew no more than that name, and took each item for a list too. It called
  `joined([[], None, [3]], 'hello')`, on which joining the items in capitals changes nothing, and held it. It calls
  `joined(['a', '', 'b'], 'hello')` now, and proves it. And the first item of a `list[int | None]` is one that is
  there: `[1, None, 2]`, where it was `[0, None, 1]`.
- **What changes around a function's body is a change of the function.** Of a removed `@retry`, another base class, an
  enum's new values or another argument in a `functools.partial`, llmproof said "no Python functions changed", and of
  the function inside a decorator that no input ran it. It calls what does something else since: the function that is
  decorated, the methods of the class, those that take such a size or such settings, the partial or the named lambda
  itself. Of 25 breaks around a function's body, changed default values among them, 0.2.0 proved 5, and 23 are proven
  now, while the 9 correct changes beside them are held.
- **A parameter by another name is the same parameter.** Of `def repeated(s, n)` that became `def repeated(text,
  count)` llmproof said "its parameters changed, so old and new behaviour were not compared", whatever else the change
  did in it. It knows a renamed parameter by its place, its type hint and what the code does with it now, and compares
  the two versions. Two parameters that changed places are compared on calls that name them.
- **The calls that a new signature refuses are named.** A default that is gone, a parameter that only a name can pass
  now, one that is called something else: llmproof checks the calls in your own code, and a note says now which calls
  of other people's code worked and raise `TypeError` since. It says so, too, of a static method that needs an object
  now, and of a property that became a method.
- **In JavaScript and TypeScript, what a call changes, tells and makes counts, not only what it returns.**
  `addItem(cart, item, price)` returns nothing, and that was all llmproof looked at: an item added at the wrong end, a
  sort that now sorts the caller's own list, a callback that is told something else or never called, none of it
  showed, and no note said so. Nor did what stands inside an object of a class, a `URL`, an error or a generator, as
  no test could write one whole. Of 19 such breaks it proved none, and 18 now, while 10 correct changes beside them
  are held. The report says what became of what, "returned undefined and left cart.total = 1" or "and never called
  onDone", and the test reads just that: `assert.deepStrictEqual(cart.total, 3)`, `assert.deepStrictEqual(told,
  [["nobody"]])`. An object of a class may hold more than it did, `_names` are its own affair, and a callback may be
  handed more. What differs from one call to the next with the same input, such as a time that is written into an
  order, is left out, and a note says so.
- **What an object keeps to itself counts by what its methods then say.** A balance kept in cents, or a rate kept as
  20 where it was 0.2, is the same account to all who use it, and it was "Behaviour changed", because `_balance` held
  another number. Only the class's own methods read an attribute whose name starts with `_`, or says that it is a
  cache, so llmproof asks them: it calls the methods of the very objects that the changed code makes or changes,
  `price(3).tax()`, some hundred runs of calls on both versions. Where one of them does otherwise, that call is the
  finding, and the report says what the object holds now and held before. Where none does, a note says so, and nothing
  is counted. Of 6 correct rewrites of a class 2 were called broken, and none is now, and all 27 breaks beside them
  are proven as before.
- **What one call leaves for the next is compared.** llmproof calls a function with the same input twice, and skipped
  one that did something else the second time: "it gives different results for the same input". Often that is the very
  bug. `def added(item, items=[])` where it was `items=None`, a cache whose key leaves out an argument that the result
  depends on, a `seen` set moved out of the function: of 13 such breaks it proved none, and 12 now. The two versions
  make the same calls in the same order, each twice and in processes of their own. Where the two runs of a version
  come to the same, neither chance nor the clock is why its results differ, and the first call that does otherwise on
  the change is shown with the calls it takes: `added(3)` a second time returned `[3]` and returns `[3, 3]`, as the
  call before it changes the default of `items`, which every call shares. A correct cache, a counter or a store that
  both versions keep are held, 10 of 10 tried. Where only the old version's results differed from call to call,
  llmproof dropped them without a word and counted the function as checked: it is compared the same way now, or a note
  says that it wasn't.
- **A function whose old version is too slow for some inputs no longer ends the check.** `fib(30)`, a recursion that
  the change gives a cache, ran out of time in the old version, and the inputs after it have no result there. The
  comparison of what both versions do when something goes wrong took them for inputs on which the two agree, and
  llmproof stopped with an `AttributeError`.
- **An attribute that became a property reads as before.** `self.total = price * count` that gives way to a property
  `total` is a common rewrite, and nobody who reads `cart.total` can tell. llmproof saw only what an object stores, so
  `total` was gone from every cart: a dataclass whose field became a property was "Behaviour changed", and in any
  other class the difference was dropped, as no test could show it, and what else had changed in the function went
  with it. It reads in each version now what either keeps on an object, whether a property gives it, a setter stores
  it under another name, or it is the class's own. A property that gives something else is proven: `assert cart(3,
  3).total == 9`.
- **A function counts as changed by its code, not by where the new lines stand.** Where `self.total = price * 2`, the
  last line of an `__init__`, gives way to `def total(self)`, the diff holds no new line inside `__init__`: they all
  stand after it. So llmproof took it for unchanged and never said that it no longer sets `total`. It compares each
  function's code with the old one now. And an edited comment no longer keeps a function that uses a changed constant
  from being checked.
- **What a function leaves in files is compared.** `save(scores)` returns nothing, and what stood in `scores.json`
  after it llmproof never looked at. A count that is always 0, a file opened with `"w"` where it was `"a"`, two
  columns the other way around, a cache that is no longer removed: of 13 such breaks it proved 1, and 13 now. Each
  call has copies of its own to write to, and what it leaves in them is read after it. The test asserts it, `assert
  json.loads(Path('scores.json').read_text(encoding="utf-8")) == {'count': 2}`, and your files end as they were. JSON
  is compared by its values, a table by its cells, other text as it reads and a link by where it leads, so another
  order of the keys, another indent or quotes around a cell are no change. Named in a note, and not counted, are a
  file that only the change writes, beside what it wrote before, and what differs from one call to the next with the
  same input, as a file does that says when it was written. A log (`.log`) is left out.
- **TypeScript types are read where they are declared.** For `quote(order: Order)`, llmproof knew only a name: it called
  the function with numbers and texts, and every call ended at the first property, in both versions alike. An interface,
  an alias, an enum, a class's shape or a generic is read now from your files, through imports, re-exports and
  `declare` blocks, and from the types of the packages they import, and inputs are made of it: members by what their
  names say, the texts and numbers the code compares each with, a union's every branch, an optional member there and
  not there. Each signature of an overloaded function has its inputs.
- **What a TypeScript finding shows is what matters.** An order with twelve members, of which one makes the difference,
  is shown with the ones its type demands, each as plain as it can be. What the type lets go, goes.
- **The plain call is tried.** `price(2)`, with only what must be given, was never among the inputs of `price(amount,
  rate = 0.2, ...extras)`, so a changed default went unseen; and a rest parameter always got one argument. It gets
  none, one, two and three now, and as many as the code asks about.
- **Lists and texts as long as the code looks.** `points[11]`, `name.slice(0, 80)` or `ids.length > 20` gets a list or a
  text long enough. A new function that reads a fixed place of a list no longer "crashes on a valid input" on a short
  one, where a list of that length works: its type can't say how many there always are, and the code does.
- **In JavaScript too, a call your tests make wrong on purpose is no valid input.** `assert.throws(() => total(null))`
  ran as an input like any other call, and a crash there was called one on a valid input. Each input goes by its own
  types now, not by whether the function has some.
- **What a function prints is compared, where printing is what it does.** A report that prints its lines, or a
  program's `main`, returns nothing of them. So a total rounded otherwise, or a line that is no longer printed, showed
  nowhere, and the report said "held". llmproof records what each call writes to `sys.stdout`, and the test asserts
  it: `assert capsys.readouterr().out == 'Total: 1.00\n'`. Blanks at the end of a line, the order of a set's items and
  the last digits of a number written out in full make no difference. What a function prints on its way to something
  else is for whoever watches it run: a debug line that the change adds or drops is named in a note, and not counted.
  So is a line that goes to a log now.
- **A class is tried in use.** Most objects are filled by calls, and `pop` on a new stack gives nothing, whatever a
  change did to it. llmproof made 40 runs of calls for a class, drawn by lot, and mostly gave each call the same
  value. So a stack whose `pop` takes its first item, a cache that forgets the newest entry or an account whose
  `deposit` replaces the balance was "held": of 27 plain breaks in classes that only their own methods fill it proved
  14, and all 27 now. It makes about a thousand runs, the shortest first, each with other values and with ones that
  come back, and reads properties, attributes, `len()` and `in` as well. A run that shows a difference is cut down to
  the calls it takes, `obj = Stack(); obj.push(3); obj.push(0); obj.pop()`, and the finding is of the changed method
  that ran in it.
- **A special method reads as code calls it.** A finding on `__len__` said `Cart(items=[1]).__len__()`, and its test
  asserted `obj.__contains__(3) is True`, which nobody writes. They say `len(Cart(items=[1]))` and `(3 in obj) is
  True` now. llmproof calls them so as well, and compares what Python makes of the answer: `False` in place of
  `NotImplemented` from an `__eq__` is no change.
- **A change inside objects of your own is proven, wherever they sit.** Python's `==` finds two objects equal only
  where their class says so, and no code rebuilds one from what it holds. So a function that gives a list of orders,
  an order that holds another, or any object beside a lock or a logger could break without a word: llmproof had no way
  to write such a difference as a test. Of 24 plain breaks of that kind it proved 4, and all 24 now. The test asserts
  the places that differ, `assert lines([3])[0].price == 6`, and where even that can't be written, as in a set of
  objects, a note says that the two versions differ.
- **A class can keep more, or keep it another way.** `self.note = ""`, added to an `__init__`, was "Behaviour changed"
  on every method, and so was a private attribute by another name, or a dict in the place of a list: of 8 correct
  changes to a class 6 were called broken, and none now. What counts is what code that reads the old object finds in
  the new one: the same class, and the same under each name it had. One attribute more takes nothing from it. One
  whose name starts with `_` is the class's own affair.
- **Of an object, only what it holds is recorded.** A logger's cache of what it writes, or a thread's number, differed
  from one run to the next, and could use up what llmproof records of one value. A dataclass with a field that isn't
  set yet turned a call that returned into an error. What an object keeps in `__slots__` was missed.
- **A value too large to record whole is compared by what was recorded of it.** Of a very large value llmproof records
  a part, and the keys, attributes or items of a set that came after it were put in the place of others. So where one
  version recorded a little less, the same dict read as another one. And a call that hands an object a long list by
  name, `mailer.send(rows=rows, subject="Hi")`, ended the check in a `KeyError` of llmproof's own. What both versions
  recorded is compared now, and nothing is said of the rest.
- **A finding on a method says what the object was, and what became of it.** It read `input obj.rate()`, with no word
  on what `obj` was, and of a method that changes its object "left self as <Cart object>", which was said of both
  versions: only the test told more. It says `Price(amount=3).rate()` now, and "left self.items as [1, 2, 3, 3]"
  against "[3, 1, 2, 3]": of an object the attributes that differ, one that only one version sets among them, and of a
  long list the place where the two part.
- **What a function tells the objects it is handed is compared.** `mailer.send(user.email, subject=...)`,
  `db.execute(sql, values)`, `db.commit()` and `out.write(line)` are often all a function does, and nothing of them is
  in what it returns. So a mail with another subject, a query without its condition or a dropped `commit()` showed
  nowhere, and the report said "held": of 15 plain breaks of that kind llmproof proved one, and all 15 now. An object
  that your code only calls is made of mocks, which record each call, what it was given and whether it was awaited; a
  file to write to is one in memory. A class of yours stands for it only if its methods take the calls made: a `dict`
  of yours is not the `client` of `client.get(url, timeout=5)`. The test asserts what differs: `assert
  mailer.send.call_args_list == [unittest.mock.call('a', subject='Welcome, b')]`. The same said in other words is no
  change: an argument passed by its name, an SQL statement laid out otherwise or with named values, a time limit
  added, two writes in one. A call that stands in the place of another, `executemany` for a loop of `execute`, is
  named in a note and not compared, as a mock can't say whether the two come to the same. So is a call that only the
  change makes.
- **A function that parses two dates is tested.** To learn what a function takes, llmproof calls it with stand-ins, and
  gives a plain value in the place of one that a part of Python written in C refuses, such as `strptime` or
  `", ".join`. The next refusal in the same words it took for a wrong guess. So it never got past the second date of
  `nights(stay)`, no input it made was one that the function takes, and nothing was checked, as a note said. Of 4 breaks
  in such functions it proved none, and all 4 now. It tells the calls apart, and which value on a line was refused: the
  name in `", ".join([name, f"{price:.2f}"])`, and not the price.
- **A check goes on where a cleaner removes its temporary folder.** Between two of a check's runs that folder is empty,
  and programs that make room on a full disk, as Windows' Storage Sense does, take such folders. The check then ended in
  a `FileNotFoundError` of llmproof's own. The next run makes the folder again now.
- **A changed default is proven.** A call that leaves an argument out gets the function's default, but llmproof handed
  the old version the new one's, as if each call passed it. So `off=0` turned into `off=1`, or `reverse=False` into
  `True`, showed on no input: of 8 such changes it proved none, and all 8 now. Each version uses its own default:
  `total([1, 2, 3])` returned 6 and returns 5, and the report says that `off` was 0 by default and is 1 now. A default
  moved into the code, `items=[]` turned into `items=None` with `items = [] if items is None else items`, is no
  change, and the calls that leave it out are compared now. Where the change gives a default to an argument that had
  none, the test passes it, as the old version needs it. The same goes for what your classes give an object: a field
  of a dataclass or a NamedTuple, an argument of `__init__`. `retries: int = 3` turned into `5` is proven on
  `Settings()`. And where the change adds a field with a default, the old version can still make each object: it was
  handed the new field, refused it, and not one call was compared. A default of the moment it was made at,
  `at=time.time()` or a made-up id, is passed by the test: left out of it, the next run found another one, the test
  failed on both versions, and a break beside such a default was left out.
- **Changes to `async` functions are proven.** llmproof awaited each call it made, but the test it wrote as proof
  didn't: `assert total([5, 2], 1) == 6` compared a coroutine, failed on the old version too, and was left out. So no
  change to an `async def` was ever a finding, in any version. The test waits now, `assert asyncio.run(total([5, 2],
  1)) == 6`, and so do those for methods, properties, calls made in turn and laws. Of an async generator llmproof ran
  nothing at all, and counted it as checked: its items are now read and compared. A new function that says `->
  Awaitable[int]` is no longer said to return another type than it declares.
- **Functions that don't say what they take are tested too.** For a parameter with no type hint, or one that says only
  `dict`, `list` or `Any`, llmproof made up values without knowing what the code reads of them. Each call of
  `total(order)` ended in `KeyError: 'lines'`, in the old version too, so nothing was compared, and the report said
  "held". Of 26 plain breaks in such functions it proved 1. It now calls the code with stand-ins first, which note
  what it does with them: the keys and attributes it reads, what it loops over, adds, or compares to what. The inputs
  are made of that, `total({'lines': [{'price': 1.5, 'qty': 1}]})` or `owing(Account(balance=0.0, limit=-1))`, and all
  26 are proven. The inputs hold what the old version reads. A key or an attribute that only the new one reads is
  named in a note, so that you can check that each caller gives it, and counts as a break only where the change made
  it up: `line['quantity']` in place of `line['qty']`, with nothing in your project that names it. How much it learns
  doesn't depend on what else your machine is doing: it counts the processor's time, not the clock's. A function that
  none of the inputs got through, in the old version either, or whose calls all ran past their time limit, is named in
  a note that says so, and no longer counted as checked.
- **Inputs whose values know one another.** llmproof made up each argument on its own, so `name` was a key of `prices`
  in 7 of 200 inputs of `price_of(prices, name)`, and no text given to `clean(text, prefix)` held the prefix and more.
  Whatever a change broke behind such a lookup went unseen: of 14 breaks that show only on related values, 9 were
  proven. A fifth of the inputs now take values from the other arguments: the keys that lead to a value in a table, an
  item of a list, a part of a text or a text it is a part of, a length, the same table but for one item, each only
  where the type allows it. All 14 are proven, on calls such as `clean('hello', 'lo')`.
- **A finding is shown on the plainest input that shows it.** llmproof made one argument simpler at a time, so a value that
  a table and an argument share stayed as it was found, and so did most of what a list or a dict held:
  `widest([{'87O4/': 4, 'abc': 0}, {'H': 0}], 'hello')`. A value is changed now in every place that has it, the items,
  keys and fields at any depth have their turn, and changes that each make no difference are made together:
  `widest([{'a': 0, 'b': 0}, {'a': 0}], 'hello')`. A short call your own tests make stays as they make it.
- **A crash inside a change you asked for is shown on a call that crashes.** A simpler input counted if the two versions
  differed on it at all, so a proof of the crash could end up on the very difference that was asked for.
- **A simpler input still matches the type hints.** On the way to a shorter one, llmproof could show a crash on
  `label([''], 7)` where the function takes a `list[Literal["basic", "premium"]]`, and say that "every argument matches
  the function's type hints". Version 0.2.0 does that. Each simpler input is held against the hints now, as the ones
  llmproof plans are.
- **An error you wrote that a new function raises is no crash.** `Raises: KeyError: if it isn't sold` over `return
  prices[name]`, a test with `pytest.raises(IndexError)` around `first([])`, `assert side >= 0`: llmproof reported each
  as "crashes on a valid input". Of 33 correct new functions like these, it called 31 broken, and so does version 0.2.0.
  An error is named in a note now, and not counted, where the function's docstring or a comment in it says that it
  raises it, a test of yours expects it, your code catches it around a call of the function, an assertion asks it of
  the caller, or Python's own protocols raise it (`__getitem__`, `pop`, division). The same error from another line than
  the one your test expects it from is still proven, and so is a `ZeroDivisionError` under a docstring that names only
  `KeyError`. "If the name is not sold it raises a KeyError" says that it does; "never raises KeyError" doesn't.
- **A call your tests make wrong on purpose is no valid input.** `with pytest.raises(AttributeError): label(None)` runs
  as an input like any call your tests make, and the report said that "every argument matches the function's type
  hints". Whether a type allows a value is now told all the way down: each item of a list of lists, each place of a
  tuple, a dataclass's fields, the values of a `Literal`, the keys of a `TypedDict`.
- **A call that never ends costs a JavaScript check seconds, and no other function its turn.** Nothing in Node can stop
  a loop from inside its process, so llmproof waited out the time of the whole run for each input that made one, up to
  four times in each version. The functions that came after the fourth in a file were never called, and the report
  counted them as checked. A run that gets no further is ended now, the inputs likeliest to end are tried first, and
  each function of the file has its turn. A check that took 292 seconds takes 20. A function that never ended, or that
  no input reached, is named in a note and not counted as checked, and so is an old version that didn't load.
- **A JavaScript function that llmproof learnt nothing of is not called checked.** With no types to go by, each call can
  end in an error of the code's own at its first line, in both versions, and the report said "held" of it. Such a
  function is named in a note now, with the error, and not counted.
- **What only a browser's `navigator` has is no crash.** Node has a `navigator` too, with six of a browser's members, so
  a new function that calls `navigator.mediaDevices.getUserMedia(...)` "crashed on a valid input". An input that asks
  for such a member is left out now, with a note, as one that asks for `document` is.
- **A JavaScript check on Windows no longer waits for the antivirus.** Its scan of the results the harness writes, JSON
  in one line, took up to 16 seconds for 10 KB each time the file opened: a check of one function that returns a list
  of texts took 80 seconds. The results are compressed now, and the same check takes 3.
- **A change that only fixes a crash is no longer a finding.** `average([])` divided by zero, the change returns 0.0
  for an empty list, and llmproof called that a change of behaviour, with a test that pinned the crash. Where the old
  version crashed by accident it had no behaviour to keep, so the report now says what the change fixed, under a
  heading of its own, and counts it as no proof. An error that your code catches where it calls the function is an
  answer, and so is an unknown key of a table in your code (`PRICES[code]`): a change there still counts. In
  JavaScript with no types, an input on which the old version met such an error is left out, as in Python. `--strict`
  counts them all.
- **JavaScript's own errors are told from yours.** A new function that assigns to a `const`, reads a variable above
  its `let` or writes to a frozen object fails whenever it gets there, and llmproof said nothing: it knew such errors
  by a short list of words. An error your code throws on purpose was one of them if the words fit, so `throw new
  Error('API_KEY is not defined')` was called a crash, and so was a text that is no number, given to `BigInt`. They
  are told now by their class, and by where they were made.
- **A JavaScript or TypeScript change outside the exported functions is checked, and so is one that only deletes
  lines.** Only lines added or edited inside an exported function counted. A change that deleted a check at the top of
  one, or altered a constant, an import, a class's field or a function the module keeps to itself, was "nothing to
  check". The file's exported functions that use what changed, directly or through others in it, now run on both
  versions, and a finding names what that is ("uses RATE, which the change altered"). What none of them uses is named
  in a note. In Go, a change that only deletes lines is checked too.
- **TypeScript and JSX are checked as your project's build reads them.** Node can't run most front ends and Next.js
  projects as they are written, so the check stopped at the first import: of `@/lib/price`, a stylesheet or a picture,
  at JSX, or at a type imported from a package like a value. llmproof now finds files by the `paths` of your
  `tsconfig.json` or `jsconfig.json`, gives a stylesheet, picture, font or text what a build makes of it, and has the
  compiler your project has installed (`typescript` 2 to 6, or `jiti` 2) read what Node can't. Errors name the lines
  you wrote, and a finding's test compiles the same way when you run it by hand. Of the source files in four real
  projects, 73 of 472 loaded before, and 428 do now. Changed React components and hooks are named in a note, as llmproof
  can't render one yet.
- **The JSON report names the other test files llmproof ran** (`stats.related_files`, the likeliest to use the
  changed code first), and those it chose but whose tests didn't run, as the time was up, say
  (`stats.related_unrun`). A report read back keeps them, and keeps `stats.unwritten`, which came back as 0.
- **Your other test files are chosen better** (`--related-tests`). Two new signals: a test named with the changed
  function's words (`test_gettext_glossary_terms`, for `make_glossary_term`), and a test file named for a module
  that imports the changed one (`test_dataset.py`, when `dataset.py` imports the changed `merge.py`). On
  SWE-bench, the tests two wrong patches break (sphinx-7440, xarray-4629) sat in files that scored no higher than
  dozens of others, and the files run were picked by name. Every test file can be chosen: only the first 400 by
  name could be, and sympy has hundreds more.
- **A test that reads your files can prove what a change broke.** A code-quality test that goes through your
  Python files (sympy's `test_code_quality.py`) now runs first among your other test files, and the run on the
  base commit happens in a copy of it: with the changed modules swapped back on import, the files on disk were
  still the new ones, so such a test failed on both versions and proved nothing. It counts only when its failure
  names a file the change made, and never for line ends alone, which a checkout may convert. On SWE-bench, two
  wrong patches (sympy-13877, sympy-20801) end a file with a blank line, which that test fails on.
- **A plugin your pytest settings load no longer hides the old code or a planted bug from your tests.** pytest
  puts your addopts before llmproof's options, so a plugin named there with `-p` loaded first and could import
  your code before llmproof swapped any of it: a test the change broke seemed to fail on the old code too
  ("already fails"), and each planted bug in that module seemed to get past your tests. llmproof now starts pytest
  itself, with its swaps already in place. On SWE-bench, scikit-learn's settings load `sklearn.tests.random_seed`,
  and the developer tests both wrong patches of scikit-learn-25102 break were left out as already failing.
- **llmproof says why it left out each failing test, and says "already fails" only of one that fails on the old
  code too.** A failing test it couldn't prove broken was always "already failing", even one that never ran on the
  old code: past the first 10, out of time, or one whose run gave no result. The notes now give the reason, and
  the JSON report lists every one (`stats.left_out`, test -> reason). A failing test the change wrote or edited
  is named as the change's own, which is for the agent to fix, not as one that already fails.
- **A busy machine no longer makes a planted bug look caught.** A run that went past its time counted as one a
  test the bug made hang, so on a slow or busy machine, a bug your tests let through could count as caught, and
  its "Your tests miss a bug" finding was lost. A run that hangs now runs again with twice the time, and the bug
  counts as caught only if it hangs again; a hang in a shared session is decided the same way, in a run of its
  own. A full run of llmproof's own tests on a busy laptop counted 3 such bugs caught, whose runs take 3 s of 20.
- **A test that reads your files is proven past many others like it that fail anyway.** Of your failing tests in
  files that read your files, 10 run in a copy of the old commit, and they were the first 10 by name. Now they are
  those whose failure names a file the change made, the only ones the copy can prove, and those whose message names
  one come first. On SWE-bench, about 110 tests of sympy's `test_args.py` fail on both versions and took every
  place, so `test_code_quality.py::test_files`, which three wrong patches break, was left out as already failing.
- **A test broken by a change that only adds functions is run on the old code.** llmproof copied the old commit
  out only to run the changed functions it already had, so when every changed function was new, each failing test
  of yours was left out with "no old version of the changed code to run it on". The copy is now made for those
  tests too. On SWE-bench, both sympy-19346 patches add only new methods.
- **TypeScript with enums, namespaces or parameter properties is checked.** Node runs TypeScript by removing its
  types, which can't run those, so a change to such a file, or to one that imports one, stopped the check with
  "TypeScript enum is not supported in strip-only mode". llmproof now runs that check's TypeScript as Node
  transforms it (`--experimental-transform-types`), finds each function on the lines it is written on through the
  transform's source map, and writes each finding's command with the flag. Two of the ten JavaScript/TypeScript
  commits on the real-repositories benchmark stopped this way (`aps-vscode-extension`, `vscode-python-environments`).
  Both are VS Code extensions: they now stop at their import of `vscode`, a module only VS Code provides (run
  51207821110), and the other eight gave the same results as before.
- **A change to JSX, Vue or Svelte is the change compared, and named as not checked.** llmproof counted only the
  files it runs as changes, so a change to `.tsx`, `.jsx`, `.vue` or `.svelte` files went unseen: with only those
  uncommitted, the check compared the last commit or where the branch left main instead, or stopped, saying there
  were no uncommitted changes. They now count, so an uncommitted React edit is what the check compares. Node runs
  none of them without your build step, so llmproof can't check them yet, and says so: each is named in a note and
  in the JSON report (`stats.unrunnable`), and when nothing else changed, the verdict line says "nothing llmproof
  can check yet changed" and how many of these files were not checked.
- **A module only the program that runs your code provides gets a stand-in.** A VS Code extension imports
  `vscode`, which only VS Code provides: the project has its types (`@types/vscode`) and no code for it, so the
  import failed and stopped the check. llmproof now stands in for a package that isn't installed but whose
  `@types` package is. The stand-in has each name the types export, and any use of one throws. Each input that
  used it is left out of every proof, so the functions that never need the host are checked. A function whose
  every input used it is named in a note and not counted as checked, and one that uses it as it loads (a class
  that extends one of its classes) stops the check, and says which name. A package that is installed but won't
  load still stops the check with Node's reason, as does one with no types at all. The harness and the findings'
  tests now share one resolver file (`llmproof-resolve.mjs`), which only builds the stand-in's source from those
  names, each a plain identifier, and never runs the types file.
- **A name your code's runtime provides and Node doesn't is no crash and no change.** A new browser function that
  set `document.title`, or used `localStorage`, was "proven" to crash on every input, and so was TypeScript built
  to CommonJS that used `__dirname`: Node, running the file as an ES module, has none of them, and the code's real
  runtime has all of them. Such a ReferenceError is now a use of the program that runs the code, like the
  stand-in above: the input is left out of every proof. In a TypeScript file, or a package's, any missing name
  counts, since TypeScript accepts only names declared somewhere (the DOM's types, `@types/chrome`, a bundler's
  `declare const __VERSION__`). In your JavaScript, which has no compiler to reject a misspelt name, only the
  globals a browser, a worker, a browser extension or a host program provides count, and a misspelt name is still
  proven to crash.
- **An input that reaches another machine is left out, never proven a change.** A change that fetched a rate from
  an API was "proven" to change behaviour ("now threw TypeError: fetch failed", "URLError: Tunnel connection failed:
  403 network blocked by llmproof"): only llmproof's network block made the call fail, and with a network it returns
  the API's answer. In Python, JavaScript and TypeScript, each call that reached for another machine (a connection,
  lookup, fetch or http(s) request llmproof refused, or a request through the run's own proxy) is now left out of
  every proof, and a note names the machine and how many inputs reached for it. A note also says when the old version
  reached out, or used what only the program that runs it provides, since those inputs are left out of the comparison
  too. So is a test of yours that fails on your code having reached for one: with a network, it may well pass. What
  a Python change does when the server can't be reached is still compared, on the inputs where both versions reach
  for it.
- **A call is made to fail however your code imports it.** llmproof makes a call such as `json.loads` fail in both
  versions, to compare how each takes it. With `from json import loads` or `import json as j` it looked for no such
  call, and with `from urllib.request import urlopen` it made only urllib's own fail, not the module's copy of the
  name, so a rewrite that dropped the `try/except` around one went unseen. Names are now followed through the imports,
  and the original fails together with each name either version of the module binds it to.
- **An import of a folder reaches its index file**, as TypeScript reads it: `from './services'` for
  `./services/index.ts`, which Node's ES modules refuse ("Directory import ... is not supported resolving ES
  modules"). One of the two VS Code extensions on the real-repositories benchmark stopped there once it got past
  `vscode` (run 51223773522).
- **A type imported without the `type` keyword is imported as tsc compiles it.** tsc drops `import { Deferred }`
  when `Deferred` is only an interface; Node keeps it and finds no such export, so the check stopped ("does not
  provide an export named 'Deferred'"). A TypeScript module now gets a value, `undefined`, for each name it exports
  only as a type, added after its own text, so every line stays where it is written. The other VS Code extension on
  the real-repositories benchmark stopped there (run 51223773522).
- **TypeScript written as a module in a CommonJS package runs as one.** With `"type": "commonjs"` in package.json,
  Node read every `.ts` file as CommonJS and stopped at the first `import` of one written as a module ("Cannot use
  import statement outside a module"), though tsc builds it to CommonJS. Such a file now runs as the module it is
  written as; one written with `require` and `module.exports` stays CommonJS.
- **asyncio is refused other machines on Windows too.** The harness and your test runs refuse Python's connections to
  other machines, but on Windows asyncio connects and sends through Windows' own calls, so `await
  asyncio.open_connection("192.0.2.1", 80)` got out: a connection to a name was refused, as its lookup is, and one to
  a numeric address wasn't. It is refused now, as are `socket.gethostbyaddr` and, on Linux and macOS, `sendmsg`.
  This machine's own name, which a server asks for, is no longer refused.
- **Your tests run whatever llmproof could call.** They ran only when llmproof could call a changed function itself,
  so a change to one that gives random results was HELD with no test run, though a test of yours that fails on it is
  proof. They now run on every change to a function, and when llmproof could call none of the changed ones, the
  verdict line says how many of your tests ran, how many of them run the changed code, and that none shows a break.
  An import error in your own code stops the check only after your tests ran and proved nothing; a package that
  isn't installed still stops it at once, as your tests need it too. Of 13 small changes that each break a project in
  a blatant way, tried on 23 December, llmproof had proven one; with this change and those below, it proves all 13.
- **A change outside functions is checked.** A constant set to 0, a lambda, a method of a nested class, a property's
  setter, a dropped export, a deleted or renamed module, a syntax error: when no function llmproof can call had
  changed, it said there was nothing to check. Such a change is now checked by running your tests on both versions,
  with a deleted module back in its place in the old one and a file that no longer parses back to its old text, and
  the report counts it as a changed module (`modules` in the JSON report). A changed module that no longer imports is
  proven too, as long as another file of yours imports it: importing a script would run it, so one that no longer
  parses is compiled instead, and nothing of it runs. A new file that doesn't parse is a crash. A finding names the
  changed function your failing test ran, not the first one of the change.
- **An import of something that isn't there is proven.** An agent writes imports from memory, and some name what never
  existed. In a new file, `from helpers import slugify`, where `helpers.py` has only `slug`, got a note at most, and an
  import of a package nobody asked for stopped the check, as if this machine were why. llmproof now reads whether it
  can be. A name your module doesn't have, a module your package doesn't have, a name nothing defines (`Optional`, with
  no import from typing) and a package that isn't installed and that no dependency file of yours asks for are each a
  finding, which says what is missing ("helpers.py has no slugify; the closest name it has is slug"). It is still a note
  where something else may be why: a file git ignores or a tool makes, a name a module makes as it runs, a package
  your files ask for, a module only a host program has (Blender's `bpy`), or packages missing here that your other
  files need.
- **`--no-mutants` runs your tests.** With planted bugs off, which is what `llmproof install aider` sets up and what
  MCP's `mutants: false` does, only the tests the change added ran, so a change that broke a test of yours was HELD
  without a word. Your tests now run once there, for any the change breaks, and the verdict line says how many did.
  `llmproof watch` still leaves them out, to answer in seconds, and now says so as it starts.
- **A constant your tests only read is checked on every run.** From the second run on, llmproof starts with the tests
  that ran code of a changed file last time, and a test that reads `settings.RETRIES` runs none of `settings.py`. When
  the change alters code outside functions, every test runs.
- **A module that no longer imports stays in the report.** A second check of the same code picks up what the first one
  found, and dropped a finding about the module itself: PROVEN became HELD.
- **A test file your change stops from loading is proof.** A change that deleted a function other code still imports
  was HELD, with a note that a test file could not be imported: a file that can't be loaded has no failing test in it
  to prove anything by. Now a test file that loads on the old code and can't on the change is a finding, checked twice
  on each version like any test: one for each cause, which names the other files it stops, and the module's own finding
  names them when llmproof has shown that the module no longer imports. So is a `conftest.py` the change breaks, which
  stops pytest before any test. A file that can't be loaded on the old code either proves nothing, and the notes say so.
- **A data file, a template or a fixture that breaks a test is proven.** A JSON file that lost a key broke a test, and
  llmproof said there was nothing to check, as no function had changed; with a change to the code beside it, it said
  the test already fails, since the old code reads the new file too. A changed file now counts when your Python uses
  it: by its name, by its folder and its kind (`folder.glob("*.sql")`), or through a template that extends it. So do a
  `conftest.py`, a module or a fixture your tests share, and what pytest reads of your settings. Your tests run for it,
  and one that fails is proven in two copies of the old commit that differ by the change alone: it passes twice in the
  first and fails twice in the second. The finding names the file, and `files` in the JSON report lists each one that
  counted. The same copies prove a test that starts your code in a process of its own (a command line's test, with
  `subprocess`): that process loads the code on disk, so the test was said to already fail. An uncommitted change to such
  a file alone is the change compared, and one made after a clean check is checked, where the last answer was given back.
- **A caller the change forgot is proven.** A function renamed or deleted while another file still calls it, a dropped
  import the code still needs, a parameter a call now must give, a function made `async`: the change breaks code it
  never touches, which llmproof never ran, so without a test of yours for it the change was HELD. llmproof now reads
  your other files for code that uses a name the change removed, or calls a function, a method or a class in a way its
  new version doesn't take, runs it on both versions, and proves it where it worked before and doesn't now: a new kind
  of finding, "Breaks a caller it didn't update" (`caller` in the JSON report, whose `callers` lists the code it ran).
  Everything that breaks for one reason is one finding, which names the rest. A caller llmproof can't run, such as a
  script no other file imports, is named in a note. Of 14 such changes to small projects with no test, tried on
  23 December, llmproof had proven none; it proves all 14.
- **What this machine lacks is never proven a fault of the change.** A change that asked `ffprobe` for a length, read a
  new environment variable, opened a file only the server has or put a question at the keyboard was "proven" to crash
  or to change behaviour: llmproof ran it on a machine without what it runs with for real. The harness now records what
  each call asked for and went without (a program, a package, a file your project doesn't have, an environment
  variable that isn't set, an answer at the keyboard, a database's tables, a service on this machine, a command-line
  argument, a time zone database, a locale, a display, a web framework's context), and compares such a result only with
  a version that asked for the same: an `except FileNotFoundError` the change dropped is still proven. A new function no
  input could run for want of something isn't counted as checked. The notes name what was missing, and for a variable
  llmproof hides because it looks like a secret, the `--keep-env` that lets it through. A test of yours that fails for
  want of such a variable no longer counts as broken by the change. What the change should have brought is still its
  fault: a file it names beside its own code, or a module it deleted. For a variable that isn't set, llmproof calls
  again with a made-up number in its place, to see whether the result rests on it; what your code does with a default
  of its own is compared as before. Of 19 correct changes of the kinds likeliest to fool it, tried on 23 December,
  llmproof had called 8 broken; it calls none of them broken now.
- **A check never changes your files.** llmproof calls a changed function hundreds of times on made-up values, in an
  empty folder, so that what it writes there goes with the folder. But a path your code makes from `__file__`, or any
  full path, led to the real file: a check of a change to a to-do app's `add` wrote those values into its real
  `todos.json`, and one of a function that deletes would have deleted. Versions 0.1.0 and 0.2.0 do that. Now the code
  llmproof calls finds each file of your project where it is, by any path, a relative one too, and what it changes, it
  changes in a copy: with `open`, `os`, `pathlib`, `shutil`, `tempfile` or `sqlite3`, or in a process it starts with
  `multiprocessing`. The next call starts from your files as they are. A change by any other way that Python reports is
  refused. A proof whose call changes files, itself or in a process it starts, names them (`CHANGES`), and the
  `conftest.py` beside it puts them back, a link as a link, when you run it by hand, after `llmproof keep` as well.
- **No program your code asks for starts.** A check of a change to `deploy()` ran its `git push` for real, once for each of a
  few hundred made-up inputs, and `os.kill(pid)` was called with numbers llmproof made up. Versions 0.1.0 and 0.2.0 do that.
  Now each program the code asks for ends at once, as if it had done what it was asked, however it is started: `subprocess`,
  `os.system`, `os.popen`, `asyncio`, `webbrowser`, `os.startfile`. A signal reaches only the code's own processes. A program
  that only looks does start, if it is installed (`git log`, `node --version`). A proof starts none either when you run it by
  hand, with `llmproof_programs.py` beside it.
- **Nor does a call reach what runs on your machine already.** A check of a change to `delete_user(id)` ran against
  the database your settings name on `localhost`, once for each id llmproof made up. Versions 0.1.0 and 0.2.0 do that.
  Now a connection to this machine is refused as if nothing listened there: through a socket, `asyncio`, Docker's
  socket, or a database driver written in C (psycopg2, mysqlclient, pyodbc, oracledb and others). A server that the
  call itself starts answers, at a port or at a path. Other applications (COM), the screen, the camera, the clipboard,
  serial ports and your password store aren't there for it either, and what would click, type or play a sound is noted
  and compared, as a command is. A note names what a function needs that llmproof keeps from it. Your own tests reach
  your machine as before.
- **The same holds for JavaScript and TypeScript.** A check of a change to a Node to-do app's `add` wrote its made-up
  entries into the app's real `todos.json`, and what a changed function started, signalled or connected to was real
  too. Versions 0.1.0 and 0.2.0 do that. Now the JavaScript llmproof calls changes copies of your files, by any
  function of `fs`, a stream or a package that uses them; starts no program; signals no process but its own; and finds
  nothing listening on this machine but a server it started itself, at a port or at a path. Node's own permission
  model stands behind that: it refuses any other write outside llmproof's folder, and any program. Your `.env` and key
  files aren't there for the code. Both versions run in your project's folder, so a function that returns a path
  beside its own code is no false alarm. A finding's test is as careful when you run it by hand: its first import is
  `llmproof-guard.mjs`, beside it. Native code opens files itself, past Node: a database that `node:sqlite`,
  better-sqlite3, sqlite3, libsql or LevelDB opens, and a picture sharp writes, are copies too, and what other
  packages' native code would reach is refused (Prisma's query engine, a Kafka client, a terminal, the password store,
  the keyboard).
- **A function that asks its own site no longer counts as checked for nothing.** `fetch('/api/items')` is an address
  in a browser, which asks the site the page came from, and none in Node: each call ended there with "Failed to parse
  URL", and a front-end's functions counted as checked. Such a request now goes unanswered like any other to this
  machine, and a note says that the function needs it.
- **`process.exit()` ends the call, not the check.** A JavaScript function that ended the process ended llmproof's harness with
  it: the functions after it were never run, and nothing said so. The call now ends there, its exit code is compared like any
  result (`assert.equal(await exitCode(() => run([])), 1)`), and the check goes on. An error that nothing catches, thrown in a
  timer or an event of the call, counts as the call's own.
- **Crashes in CommonJS files are proven, and so are functions that return a promise without `async`.** A new function
  that crashes on a valid input was never reported where its file uses `module.exports`: Node names such a file by its
  path in an error, and llmproof looked for a URL. A changed function that returns a promise, but isn't written `async`,
  was compared and then dropped, since its test compared the promise with the value. A note now says when a function
  returns a promise where it returned a value, as code that doesn't await it breaks.
- **A changed command is proven.** llmproof now compares what each version asks other programs for: `git push --force` where it
  was `git push`, `docker kill` for `docker stop`, a step left out, other text on a program's input. The test says which:
  `assert programs == ['git push origin main']`. The same thing asked for another way is no change: flags in another order,
  `python -m pip` for `pip`, `shutil.rmtree` for `rm -rf`. What a program would have said isn't known, so a result that rests on
  it is left out, and a question put another way is named in a note. Each program is also made to fail, and to be missing: a
  `check=True` the change drops is proven, and one it adds is named in a note.
- **Both versions run in the same place.** The old version ran from a copy of the old commit, so a function that returns
  a path beside its own code, or an error that names a file, was "proven" to change when nothing had. It now runs in
  your project's folder too, and finds each file the change touched as the old commit has it. Of 5 correct changes to
  functions like these, tried on 23 December, 4 were called broken; none is now.
- **A `.env` file stays yours.** Code that loads one as it is imported (`load_dotenv()`) read your real tokens into its
  results, and a proof in `.llmproof/` could hold them. Files whose names say that they hold secrets (`.env`, private
  keys, `.netrc`) aren't there for the code llmproof calls, unless git keeps them (`.env.example`). A result that rests
  on one is left out, and a note says so.
- **A loop that became a pool of processes is no change of behaviour.** Each process has copies of its own, so what one
  writes isn't there for another. A result that rests on such a file is left out, and a note names it.
- **What your code does without a file is compared as it happens, not by one call's name.** To see how a change handles a
  missing file, llmproof made one named call fail (`open`, `Path.read_text`), and only the calls the new version makes. So a
  rewrite that copes as before by other means was "proven" to have dropped its error handling: `if path.exists()` for
  `try: open(path)`, `check_output` for `run`, `httpx` for `requests`. And a dropped `if path.exists()` went unseen, as
  nothing said the file could be missing. llmproof now notes the files and folders of your project that a call reads, lists,
  removes or asks about, and calls both versions without each: no such file, whichever way the code looks. The other failures
  (malformed JSON, a file that can't be written, a folder that can't be made, a program that fails or isn't installed, a server
  that can't be reached) now meet every call of that kind that either version makes, each with its own library's error. Only an
  input on which both versions met the failure counts. The test names what it runs without (`GONE = ['settings.json']`); the
  `conftest.py` beside it moves that aside and puts it back, also after a test that was stopped halfway. Of 8 correct
  rewrites tried on 23 December, 5 were called broken; none is now. Of 7 dropped safety nets, 3 went unseen; all 7 are proven.
- **A crash inside Python's own library is that of your line that calls it.** `os.path.join(None)` fails in a line of Python's
  own, where `len(None)` fails in yours. In a new function, llmproof reported such a crash only from Python 3.11 on, which
  freezes that module, and only for a check started in the project's folder. Now it does on every Python, from any folder. So
  does one of `json.loads(None)` or `Path(None)`, which Python refuses with a `raise` of its own, as it does malformed text.
- **A module the change stops from loading is proven wherever the error was raised.** A dataclass whose fields are in the wrong
  order, an enum with a value twice, a regular expression that doesn't compile, a constant read from malformed JSON, an option
  defined twice: Python's own library raises the error, and llmproof took any error raised outside your project for the
  machine's. The check then stopped, or was HELD where nothing else imports the module. Of 7 such changes tried on 23 December,
  it had proven none, and now proves all 7. So is an error a package raises for how your code uses it (a second route of the
  same name). One that may be about this machine is still no proof (a package that can't load, no network, a missing library or
  graphics card), and a note says what it needs. A module nothing imports is now loaded too, if it only defines things.
- **A new file that can't load is proven.** It has no old version to compare with, so a new file whose own code is wrong was at
  most named in a note, beside a change that is fine, and one with no function in it (dataclasses, models, settings) was never
  loaded: "nothing to check". Now both are loaded, and one that can load on no machine is a crash. So is one that reads a file
  the change should have brought. An old file that no longer loads is a behaviour change even where all that changed in it is a
  new function. What only this machine lacks is still no proof: a note names it.
- **A name nothing defines is proven in a new file that no other file imports yet**, if the file is in a package of yours or the
  name is written like a constant (`LIMIT = MAX_ITEMS`). It was only a note, as the program that runs a script may give it names.
  It still is one for any other script, and where your own code runs the text of files (`exec`, or settings split by `include`).

## 0.2.0 (22 December 2026)

Everything since 0.1.0. The release candidate, 0.2.0rc2, came out earlier the same day; the first 5 changes below
came after it.

- **JavaScript, TypeScript and Go are no longer a preview.** By the rule set for them in November, each was to
  leave preview once a run on real projects showed it with no false alarm. On 22 December, ten AI-written commits
  in public JavaScript and TypeScript projects and ten in Go projects, picked by fixed rules
  (benchmarks/pickrepos.py), gave none (run 50957820592): one real behaviour change, in DaBinBinah/gemini-mcp-bridge,
  is the change its commit made; 15 commits HELD, and 4 STOPPED, each for a reason the README now names. A run at
  0.2.0's code gave each of them the same verdict and findings (run 51104790500). A check of them no longer says
  it is a preview.
- **Files a tool built are left out of JavaScript, TypeScript and Go checks.** A minified bundle, compiled output
  that names its source map, or a file marked `@generated` or `DO NOT EDIT` in its first lines is no longer
  checked, wherever it sits, nor is a Go file that Go's own rule calls generated (`// Code generated … DO NOT
  EDIT.`). A check names each one in a note. Checking one tested the tool that built it, not the change: the first
  JavaScript set picked for the real-repositories run (22 December) had a commit that changed nothing but a
  committed, minified bundle. The picker (benchmarks/pickrepos.py) now leaves such commits out too.
- **A module that stops importing after a hang keeps what was found.** After calls that hang, llmproof starts its
  harness again. When the module's import then ended it (usestrix/strix, in one of five real-repositories runs, with
  exit code 0), every result for the module was dropped as "could not import", though the runs before had imported
  it and checked its functions. They are now kept, what was left goes unfinished as when the restarts run out, and
  a note says why.
- **A big Go file is read whole.** llmproof's Go reader printed what it found, and a run keeps only the last
  20,000 characters of what a process prints, so a file with many functions came back cut short and the check
  said "llmproof's Go reader failed". The reader now writes to a file. Two of the ten Go commits in the
  real-repositories run (22 December) hit this.
- **TypeScript's own import names are followed.** A TypeScript project written as ES modules imports
  `./rate.js` for `rate.ts`, the name the compiled file will have. Node stops there; llmproof's harness, and
  the hook a finding's test runs with, now try `rate.ts` (and `.mts` for `.mjs`, `.cts` for `.cjs`). One of the
  ten JavaScript and TypeScript commits in the same run stopped on it.

- **Your other test files run side by side.** The sweep of your other test files likeliest to use the changed
  code (`--related-tests`) ran its processes one after another; it now runs as many at once as `--jobs` allows,
  the likeliest files still first. On SWE-bench (run 50872329251), where all of them fit in their time they took
  about half as long (astropy-14508: 42 s, now 15 s), and where they don't, more of them ran (sympy-24443: 4 files,
  now 21); the median case took 78 s, where it took 83. `--jobs`'s help now says all it sets.
  A test that fails there is still proven broken alone, in fresh processes, or left out.
- **llmproof removes nothing that is not inside a folder it made.** One bug planted in the code that removes a
  check's folder (`top = None`, by mutmut) made it list the current folder instead, as Python's `os.scandir(None)`
  does, and remove all it held: on GitHub's runner, a checkout's `.git` and source. Each removal now checks first
  that the folder, given in full, is or lies inside one named as llmproof names its own (`llmproof-` and eight
  letters, digits or underscores), and a folder is listed only when given in full. A wrong path fails at once,
  and nothing is touched.
- **What a link in a check's folder points to is never changed.** When an entry in a check's folder couldn't be
  removed at first (in a folder that can't be written, say), llmproof made it and its folder writable and tried
  again. On Linux and macOS, given a link, that went through the link: the file it pointed to, outside the
  check's folder, got the link's own mode, 777, which lets any user on the machine write to it. Code in
  `--isolate`'s sandbox could set that up for llmproof to finish. A link's own mode is now changed only on
  Windows, where its read-only flag stops its removal and changing it follows no link.
- **Your tests run when no bug can be planted in the changed lines.** A change whose lines hold nothing to plant a bug in (a call swapped for another, a new name) left your tests unrun, unless it added some: no test it breaks was looked for, in your tests or your other test files, and the calls your tests make were never recorded as inputs. On SWE-bench, three wrong patches were checked that way. `--no-mutants` and `watch` still run only your new tests, as before.
- **Objects made with arguments and given state are written down too.** Pickled by Python's own `__reduce_ex__`,
  sympy's `Float` is `Float.__new__` given its digits, then its precision as state; older sympy's own
  `__reduce_ex__` makes it by a call, `Float(digits)`, then gives it that state. A value made either way is now
  recorded as pickle makes it, `_restored(Float, {'_prec': 53}, (0, '1', 0, 1))` or
  `_given_state(Float((0, '1', 0, 1)), {'_prec': 53})` in a proof, and kept only when it comes back equal. On
  SWE-bench, 639 calls sympy-20801's tests make to `Float.__eq__` were left out for that, and expressions holding
  such numbers with them. Recording never sets state on an object the class hands back again for the same
  arguments, as a cache does, nor state that comes back as other kinds than it was: on SWE-bench, `Symbol('x')`,
  made again to record a call, was the `x` sympy-19346's tests held, and the assumptions set on it, a dict of their
  own written down as a dict, broke two of them.
- **A changed helper's tests are run first.** A test rarely names a private function (`Dataset._stack_once`): it
  calls the public one that does (`Dataset.stack`). Among your other test files (`--related-tests`), those that name
  a public function calling a changed private one, in the same file, now count as naming the change, so they run
  first. On SWE-bench, xarray-7393's wrong patch changed `_stack_once`, and the minute those files get went on
  test_plot.py, test_plugins.py and test_backends.py, while every test file that names `Dataset` ranked alike.
- **A test your change breaks is found among many that fail on both versions.** Only the first 10 failing tests were
  run on the base commit, four times each; when more fail, one run there now picks out those that pass on it, and
  only those are checked. On SWE-bench, 215 of xarray's other tests failed on both versions in its image (packages it
  lacks), so a test a wrong patch broke could be the eleventh, and never checked.
- **A new test that checks only what was already true is no finding when another new test catches the change.**
  "Your new test can't fail" now needs every new test that runs the function to pass on the old code too. On
  SWE-bench, sphinx-11445's accepted fix was flagged: one of its three new tests passes on the old code, while the
  other two fail there and catch the change the issue asked for.
- **git ending while the old version is written out is said in words.** It ended in `BrokenPipeError`, from the
  write to `git cat-file` and again from closing the pipe; it now reads "git cat-file could not read <file> at
  <commit>", as for an object git can't read.

- **Tests your change breaks in files the check wasn't given are found.** When only some of your tests run
  (`--tests`, or the test files that import the changed modules when your whole suite is too slow), llmproof also
  runs up to `--related-tests` (default 25) of your other test files, the likeliest first to use the changed code:
  one that imports a changed module, one that names a changed function or a setting the intent names, one beside the
  changed file or in a tests folder above it. They run a few to a process before llmproof plants bugs, for twice the
  time your chosen tests took (a minute at least, one `--suite-timeout` at most) and half the `--budget` left. A test
  there that fails on your code and passes on the base commit, twice each way, is a finding, as is any test of yours
  the change breaks, and it says which of those files it was found in. On SWE-bench, PatchDiff judged most of the wrong patches here
  wrong by a developer test they fail in a file the fix's own tests never touch, and the check, which ran only those,
  never saw it. `stats.related` counts the files run.
- **A setting the intent names asks for changes in the functions it is handed to.** The task "Using `rst_prolog`
  removes top level headings" asks for a change in `prepend_prolog`, which a parser calls as
  `prepend_prolog(content, self.config.rst_prolog)` (SWE-bench sphinx-11445); that change was reported as one the
  task didn't ask for, on the accepted fix too. A setting counts when the intent writes it as code does, with an
  underscore, in a sentence that asks for a change. The report says which function hands it over.
- **`--isolate`: your code in the system's own sandbox.** Every process that runs the code a check runs, and every
  process it starts, gets no network at all (not even this machine's other programs), writes only in llmproof's
  temporary folder, and has an empty home folder of its own, so SSH keys and cloud credentials are out of its reach.
  It reads the system's folders, your project, and the Python, Node or Go it runs on. Linux uses bubblewrap (the
  sandbox Flatpak uses), with namespaces of its own and a root holding only those folders. Windows uses an
  AppContainer, Windows' own sandbox for apps, with no capabilities; the first time, llmproof lets it read your
  project and its Python by adding one entry to their permissions, and `llmproof clean` takes them back. Raw
  sockets, `ctypes`, Node's own sockets and Go's `net.Dial`, which got around llmproof's network block before, get
  nowhere. Where the system has no sandbox llmproof can use (macOS, or Linux without bubblewrap), the check stops and
  says what to do.
- **Functions that take an exception are checked.** llmproof made no exception to pass one, so a function like
  `describe(error: Exception)` was left unchecked (on tabato/viral-ops, nothing at all was checked). It now makes
  the class with a message, with no arguments and with two, and for a broad class (`Exception`, `OSError`) the common
  errors that belong to it too, as Python makes them: `ValueError`, `KeyError`, `TimeoutError`, `FileNotFoundError`
  with its errno, and others. A project's own exception class that keeps Python's constructor is made the same way;
  one with a constructor of its own is still made from its type hints.
- **Functions that take one of your abstract classes are checked**, with your subclasses of it that aren't abstract
  (up to six, from the changed function's module and the modules it imports), each made as llmproof makes any
  class. Before, an abstract class meant the function was skipped. The standard library's and installed packages'
  abstract classes are left as they were.
- **`*args` and `**kwargs` get what your tests pass there.** llmproof left them empty, and passed over every call
  in your tests that gave them something: a function such as `Point.__new__(cls, *args, **kwargs)` (sympy) was only
  ever called as `Point()`. Arguments past the named ones now go to `*args`, and keywords the function doesn't name
  to `**kwargs`, as in your tests' calls; a type on them (`*values: int`) gets values of that type too. Nothing else
  goes there: no guesses where nothing says what the function takes. The tests llmproof writes spread them as
  your code would: `total(1, 2, 3, rate=5)`. A class's calls in your tests are now also inputs for its `__new__`.
- **A parameter added before `**kwargs`, or dropped with a default, no longer stops the comparison.** The old
  version is handed each value by its parameter's name, where before it got them by place; one only it has takes
  its default. A parameter added before others passed by place still stops it, as callers that pass them by place
  would now give different ones.
- **After a parameter llmproof leaves at its default, the rest are passed by name.** A parameter it can't make
  values for (a callback, say) stays at its default; the ones after it were passed by place, and so into its place:
  `f(1, 5)` gave the callback the 5.
- **A difference llmproof saw and couldn't prove is said.** A finding is kept only when its test fails on your code
  and passes on the old code; one whose test doesn't was dropped without a word. A note now says how its test
  behaved (up to three such notes a check), and for a test that reported nothing (it didn't load, or pytest didn't
  start) what pytest said.
- **A proof is checked on the old code even where a pytest plugin imports your package first.** pytest loads its
  plugins before any `conftest.py`, and some import the package they serve (astropy's import astropy), so the run of
  a proof on the old code ran your code, failed as on yours, and the proof was left out (astropy-14508 on
  SWE-bench). The old copy's folders now come first on that run's path, where every import finds them.
- **Functions that take a class or a callback are checked.** `type[X]` and `Callable` were "cannot make values", so
  the function went unchecked (xarray's `_stack_once(index_cls: type[Index])`, sphinx's `connect(event, callback)`,
  and every function that takes a key, a hook or a model class). `type[X]` gets your subclasses of X that aren't
  abstract and X itself, up to six, each passed as the class. A `Callable` gets lambdas a test can show:
  `lambda first, *args, **kwargs: first` where giving back its argument is what it must return, and
  `lambda *args, **kwargs: <value>` returning values of the type it declares (with none declared, `None`, `True`,
  `False` and `0`, and a crash on them is no proof). A function as a default (`key=str.lower`) is passed too, with
  lambdas in its place.
- **NumPy arrays are inputs, and are compared by what they hold.** A parameter typed `numpy.ndarray` or
  `NDArray[numpy.int64]` was "cannot make values"; it now gets arrays of that dtype (of floats where none is named,
  a guess): none at all, one value, both signs, NaN and infinity, two rows. An array your tests pass is an input
  too. An array result was compared by its text, which shows a long array's first and last few values only, rounded
  to 8 digits, so a change in the middle went unseen; arrays are now compared by dtype, shape and every value (past
  1000 values, by a digest of their bytes) and NumPy numbers by type and value, and proofs check them with
  `numpy.testing.assert_array_equal`. llmproof never imports NumPy itself, only reads what your code made.
- **A callback also records its calls, so a retry loop is checked by how often it tries.** A `Callable` parameter
  also gets a `unittest.mock.Mock` that returns a value of the type the callback declares, and one that raises
  `RuntimeError('callback failed')`. The calls each one got are part of the outcome, even where the function raises:
  a `fetch(load)` that gives up after 2 tries, where the old code tried 3 times, raised the same error and looked
  the same. The proof checks `load.call_count` and `load.call_args_list`. A mock is never counted as an argument the
  function changed.
- **An array the function changes in place is compared by what it holds afterwards,** as lists and dicts already
  were: `values /= 2` against `values /= 3`.
- **Where two outcomes read alike, the difference in the arguments is said:** "raises RuntimeError: callback failed
  after calling load 3 times" against "... 2 times", or "and left items as [1]", not the same sentence twice.
- **A changed line that none of llmproof's inputs ran is said.** A function held when every input it tried agreed,
  even where none of them ran the line that changed, as behind a branch only one number reaches: there it had tried
  nothing, and said nothing about it. A note now names each such line (up to three, and how many more), the JSON
  report's `stats.unreached` counts them, and a test of yours that runs the line gives llmproof inputs that do.
- **llmproof searches for inputs that run the changed lines its first inputs missed.** For up to `--search` seconds
  a function (default 5; `0` turns it off), it nudges inputs that ran the function, as coverage-guided fuzzers do:
  a number one more or less, doubled or negated; a text a character longer or shorter; a collection an item longer
  or shorter; and, half the time, the numbers and texts the code compares with. Every nudge stays within its
  parameter's type. A nudge that runs a line of the function no input ran is nudged again, and one that runs a
  changed line joins the inputs (up to six for each line, each once a second call gives the same result), so the
  old code is compared on it like any other. Behind `if amount >= 1000 and code.startswith("vip-")`, where no first
  input had both, the search found the change and proved it. A note says how many changed lines it found inputs
  for, and `stats.searched` counts them. It gives up after 150 nudges in a row that run no line none ran before, so
  a search that is getting nowhere costs less than its full time.
- **The calls your tests make to the changed functions are inputs too.** As your tests run (the run that finds which
  test runs each changed line), llmproof records the arguments of up to `--test-calls` different calls to each
  changed function (default 30; `0` turns it off), then runs them on both versions like its own inputs. A call is
  kept when each argument can be written down as a recipe that rebuilds an equal value: plain values and collections,
  dataclasses, objects whose pickling is a call with such arguments (sympy's `x + 1` is
  `Add(Integer(1), Symbol('x'))`), and objects pickle makes again from their attributes, such as a cart a test filled
  with `add()`. Such an object is kept only when the one made again is of its class (a subclass of `list` is never
  written down as a list) and equal to it, by its own `==`, or attribute for attribute where it has none. Each value
  goes to its parameter by name, keywords and `*args` included. Behind `if is_valid(order.get("coupon"))`, with the
  coupon made at run time, no input llmproof made up or searched for ran the changed line; the test that passes one
  did, and the proof shows its call, coupon and all. The search starts from these calls too, for the changed lines
  they still miss. A note says how many ran, `stats.captured` counts them, and `stats.unwritten` counts, by argument
  type, the calls left out because an argument couldn't be written down.
- **Task checks close the pipes to your agent once it has answered.** They were left for Python's garbage
  collector, which, where warnings are errors, failed whatever ran when it got to them.
- **`--isolate` on Windows works with Python 3.9.** In the sandbox on GitHub's Windows runners, Windows won't give
  a file's full name, and Python 3.9.13's `Path.resolve()` stopped there ("Access is denied"), so pytest loaded
  no proof's `conftest.py` and every proof was left out. There, it now goes on as `os.path.realpath` does, as
  `Path.resolve()` does from Python 3.10 on.
- **`F: callable` is a callback.** A parameter typed with the built-in `callable` (Solverz writes `F: callable`)
  is made as one typed `Callable`, where llmproof couldn't make values for it before.
- **A function written with its module or class before its name is named.** An issue that says the root issue is
  `io.fits.Card._format_float()` (astropy.io.fits.card's `_format_float`) named nothing, because a name with dots
  before it never counted, so the accepted fix's change, which the issue asks for, counted as a behaviour change
  (SWE-bench astropy-14508, once its proof ran on the old code). A dotted name now counts when every word before the
  name is a part of the function's module or class, case aside; `os.path.join` still names no `join` of yours.
- **Type aliases are read as what they stand for:** `type Grid = list[list[int]]` (Python 3.12), and NumPy 2.5's
  `NDArray[X]`, which is one.
- **Classes and functions are recorded by name.** A class or function that a call in your tests passed, or that a
  function returned, was a value llmproof couldn't write down, so the call was left out as an input, and any two
  functions returned looked the same. One a test can import by its name (yours, or Python's own, as `len`) is now
  written as that name; a lambda, one made inside a function, or one a decorator hides still isn't.
- **A timer the code under test arms no longer loses a proof.** Code that arms faulthandler's timer with
  `exit=True` could end llmproof's pytest run before the test was reported, and a proof that failed as claimed was
  read as missing and left out (now and then: pytest cancels the timer once a failure is reported, so it lost only
  the race to write the failure out). The timer is cancelled as each test's body ends.
- **Laws the old code kept.** On the first 50 inputs of each changed function, llmproof checks six laws a function
  may keep: applied again to its own result, it changes nothing more; a function beside it, found by name (`dumps`
  and `loads`, `encode` and `decode`, `to_dict` and `from_dict`, `rgb_to_hex` and `hex_to_rgb`), undoes it; two
  objects built alike are equal and hash alike; two objects that compare equal hash alike; the order of its first
  two arguments makes no difference; it leaves the arguments it is handed as they were. A law the old version kept
  on every input it applied to (at least 5, and at least 2 where the function changed something), and the new
  version breaks, is a finding of its own: "Breaks a law the old code kept", with a test that checks the law on that
  input, which fails on your code and passes on the base commit. The intent doesn't set these aside, as it does a
  behaviour change. Only an intent that asks for a change made in place sets aside "leaves its arguments alone".
- A comparison (`__eq__`, `__lt__` and the like) whose other argument has no type hint is given another object of
  its class, and first the same object and near copies of it (its text in another case, or with spaces around).
  Before, it was given any value at all, which is never equal.
- **A crash where the old code returned is a finding, even where the task asked for the change.** The intent sets
  aside a behaviour change in a function it names. It no longer sets aside one where the new version raises by
  accident (not from a `raise` statement, in your own code) on an input the old version returned on, and whose
  values llmproof didn't guess: a call your tests made, or values of the types the parameters declare, default to,
  or are used as. Found on SWE-bench (astropy-14508), where the wrong patch's `_format_float` raised `ValueError`
  on `1e-09`.
- **A method that now overrides an inherited one is compared with it.** `__eq__`, `__hash__`, the orderings,
  `__bool__`, `__len__` and `__contains__`, defined by a class that inherited them before, are compared with what
  the class did then, laws included. Found on SWE-bench (sympy-20801): `BooleanFalse` gained an `__eq__` and with
  it lost the hash it had from `Basic`.
- **Properties, `__new__` and class attributes are checked.** A property is read on an object (`obj.total`) and
  compared like a method; `__new__` is called through its class, like `__init__`. A class attribute the change
  adds, removes or sets to something else makes the methods that read it targets, the class's own and those it
  inherits from classes in the same file. All three were skipped before (SWE-bench's sympy-22456 and
  sympy-22714 changed nothing else).
- **A parameter with no type hint takes its type from what the code does with it**, in either version:
  `f"{value:.16G}"` formats a number, `value.strip()` is a text's, `value.items()` a dict's. Before, the name alone
  decided, and `value` was a text. `Hashable` and the `numbers` types (`Real`, `Integral`) are made too.
- **A harness run that ends on its own loses only the call it was on.** The harness saves its results once the
  module imports, and between functions as it goes, so a run ended by the system, by its time limit or by the code
  it calls is run again without that call, noted with why. Before, every result for the module was lost, and the note read
  "could not import" with the last line the run printed (on SWE-bench, a warning sympy printed).
- The argument-order law applies only to two parameters whose names say they play the same part (`a` and `b`,
  `x1` and `x2`, `left` and `right`): `price(cost, n)` gives `cost * n` either way round, and still isn't meant to
  be called both ways.
- An intent that names `format_float` or `clean_name` asks for a change to it: words like "format" and "clean" say
  a change keeps behaviour only as whole words, not inside a function's name.
- **Faster proofs.** The runs that confirm each proof (twice on the change, once on the old code) run side by
  side, as many at once as `--jobs` allows: the checks step takes about half the time.

- **Task checks (`--task-checks AGENT`), optional.** Your coding agent writes pytest checks from the intent and
  the old code, without seeing the change. Each check is read against an allowlist before any of it runs, and runs
  twice on each version with a guard on, from the moment the first check's file loads until the run ends: no
  processes, network or native code, no writes outside the run's temporary folder, and no reads outside your
  project and Python's own folders. Each check gets a file of its own with only the imports it uses, so a check
  that can't load on one version (a function the change adds) costs no other check its result. Each one is reported as failing
  on your change, confirming the task, not fitting your code, blocked or left out. A check that hangs on your
  change, where the old code finished, fails, and costs no other check its result. Task checks are kept apart from
  the proofs and don't change the verdict unless you add `--count-task-checks`. `claude` runs with no tools and no
  settings files. `--task-checks-timeout` sets how long the agent has to answer. The answer is cached, and
  `--fresh` asks again; `--count-task-checks` without `--task-checks` is an error, not a silent no-op.
- **Task examples (`--task-examples`), optional.** Issues and pull requests often show what code should do as a
  `>>>` or IPython session. llmproof reads it from the intent, checks every line against the task checks' allowlist,
  and runs it as Python's prompt would, as one session, twice on each version with the task checks' guard on. Each
  line the task shows an output for gives what the intent shows, still gives what the old code gave, gives
  something else, or shows what the old code gives. When nothing in the example changed, though it shows an output
  the old code doesn't give, the report says the change may not do what the task asks. No model is asked, and task
  examples never change the verdict: an example can show what another version gave. A pull request's text is read
  as it was written, without its folded release notes.
- The task checks' allowlist is tighter: a module imported whole is used only as `module.name`, and in each file
  llmproof writes, the builtins a check may not use refuse until the check binds the name itself. Before, `m = io`
  then `m.FileIO(...)`, or `open` bound in a comprehension, got past the allowlist (the guard still held).
- Task checks and task examples check each attribute they read and each name they import as they run, not only
  as written: a module of yours that imports `sys`, or a class that keeps it, no longer gives them a way to it,
  and through it to the guard's own state. The guard takes the run's temporary folder as pytest starts, so
  nothing that runs later can move it by changing the environment.
- What task checks and task examples say is redacted like the rest of a report.
- `llmproof check` exits with 1 whenever the verdict is PROVEN, counted task checks included.
- The note about tests that already fail names the first three. A function that only those tests run is
  reported as one no test covers, and the note now says which tests were left out.
- **A change in a function that a named function calls is asked for too.** When the intent names a function
  that calls the changed one, directly or through one other function, in any file, the change is listed as asked
  for, with the function it came through. Found on SWE-bench (sympy-13031): the issue named `hstack`, the accepted
  fix changed `row_join`, which `hstack` calls, and llmproof counted it. Calls are read as they are written: a
  variable is never a call, a method is reached only as `x.name`, and through `self` or `cls` only from a class
  that can run it. Found on sympy-15017, where `Matrix.rank` keeps a list in a variable named `zeros` and the
  arrays' `zeros` calls the changed `_new`: the change looked asked for, and a wrong patch went unflagged.
- **A call that holds the interpreter past its time limit times out alone.** One long C call, such as
  `[0] * (2**31 - 1)` on a generated size on macOS, where nothing caps memory, kept the harness's watchdog
  thread from running. The harness was stopped from outside a minute later, and every result for the module
  was lost, a change proven on another input with them. Now faulthandler's timer, which needs no interpreter,
  ends such a call 1 to 3 seconds past its time limit, and the function is checked again with that call
  recorded as a timeout. Found by CI on macOS.
- **Recording a value never reads a file, or ends the check.** An object holding a file opened for writing
  (llmproof's own Watchdog) made the harness fail as it recorded what a call left in the object, and every result
  for the module was lost, reported as "could not import"; a constructor given such a file was recorded as raising.
  A file opened for reading would have been read to its end. Files and streams are now recorded by their mode
  (in-memory ones by what they hold), never read, and an argument that can't be read after the call is recorded as
  truncated. In a sequence of method calls the object is no longer read between steps, which could leave an
  iterator it holds empty for the next step. Found as llmproof reviewed its own change.
- **Code llmproof checks can't end the check through that timer.** faulthandler has one timer per process. A
  function being checked that armed it with `exit=True` ended the harness seconds later, and every result for the
  module was lost; one that cancelled it took the hard stop away. The code the harness checks now gets stand-ins
  that do nothing. Found as llmproof reviewed its own change.
- **A function copied into another file no longer hides the tests that run it.** Python counts two functions as
  equal when their code and first line are, whatever their files. The recorder that notes which test runs each
  changed line looked a function's file up by the function, so once a copy in another file had run (a vendored
  module, say, or llmproof's own pytest plugin, which runs as a copy), the original's lines counted as the copy's:
  no test ran them, their planted bugs counted as untested, and the test did not count as reaching the changed
  file. Both of llmproof's line recorders now look a file up by its name. Found as llmproof reviewed its own
  change.

## 0.1.0 (14 December 2026)

First version, for Python projects.

- `llmproof check` gives one verdict:
  - **PROVEN:** failing tests.
  - **HELD:** no proof, and exactly how much was tried.
  - **STOPPED:** the check could not run, and why.
- **A test of yours that the change breaks is proof in itself:** one that passes on the base commit and fails on
  the change, twice each way in fresh processes, and that the change didn't write or edit. It is reported first,
  with the command that runs it; tests that fail on the base commit too are left out, as before.
- It finds these, each with a pytest file that llmproof has run twice in fresh processes:
  - behaviour changes against the base commit;
  - crashes and wrong return types in new functions;
  - new tests that can't fail;
  - planted bugs your tests miss.
- Intent comes from `--intent`, the commit messages, the pull request, or the agent's task. A behaviour change in a function the intent names is listed, but not counted.
- Every breaking input is shrunk, and each finding names the changed line it runs.
- `--json` gives a fix packet per finding.
- `llmproof review` is the same check, advisory, with `--markdown` for pull-request comments.
- Secret-looking environment variables never reach the code under test.
- Inputs come from the project's own tests (literal calls to changed functions), as well as typical calls, edge cases and seeded random values.
- Planted-bug results are cached, and planted bugs run in parallel.
- `llmproof install claude|cursor|vscode|copilot|gemini|aider|codex` connects an agent in one command. There is also a Claude Code plugin.
- The GitHub Action (`DeChuks-hub/llmproof@v0`) comments on pull requests. It uses two workflows, so pull-request code never runs next to a token that can write. `llmproof render` turns a saved result into the comment.
- `benchmarks/` measures catches, false alarms and time on patches whose correctness is known.
- `benchmarks/realrepos.py` and the `real-repos` workflow run llmproof on 20 real repositories' AI-written commits, on GitHub's throwaway machines, with no token permissions and no secrets.
- From the first batch of those repositories:
  - A changed module that no longer imports, where the old version did, is proven with a test that imports it. A merged agent pull request had deleted a helper its package's `__init__` still imported.
  - When none of the changed code can be imported, the check stops and says why. It used to report HELD after checking nothing.
  - A function that passes on `*args` or `**kwargs` is not blamed for argument errors, since llmproof leaves those empty.
  - A change that shows only on inputs using a value the intent names ("Converter 3.19") is listed as asked for.
  - Long values that start alike are shown from where they differ.
  - A new kind of planted bug deletes an entry of a list, set or dict written one per line. llmproof says when it can plant no bugs at all.
  - Notes about errors say the file and line they were raised at.
- From batches 2 to 4:
  - The old version is copied whole from git's object store. The export used to keep only Python and a few data file types, so old code that read a `.js` file failed only inside llmproof: a false "behaviour changed".
  - Every process, and every function inside it, runs in an empty folder of its own. A session file one run wrote used to leak into the next.
  - A `KeyError` for a key missing from a dict llmproof made up is not a crash, since a hint like `list[dict]` doesn't say which keys a function needs.
  - A test file that can't be imported no longer stops the rest of the suite; a note names it.
  - Pytest settings that name a plugin this Python lacks (`--cov`) are left out, with a note.
  - When the whole suite is too slow, the test files that import a changed module run instead.
  - A difference caused by a relative path missing from llmproof's empty working folder says so.
  - The line recorder switches off when the test session ends. Left on, it raised `'NoneType' object is not callable` while Python shut down.
  - Notes about a test run that won't start quote pytest's own error line, and the note about leftover planted bugs says "fix these first" only when there is something to fix.
- From the final pass over all 20:
  - An import that fails on a name the change deleted is proof, even where the old version can't be imported here. semantic-link-labs's old version needs Microsoft Fabric. The test runs on the new code only, and the report says so.
  - Relative imports reach into folders without an `__init__.py`: `routes/chat.py` that imports `..models` is `api.routes.chat`.
  - A crash on a key missing from a dict llmproof made up is set aside again after shrinking, which can take the key out of the input.
  - `realrepos.py` retries installs on Python 3.12 and 3.11 when an old pin has no build for 3.13, installs extras one at a time when one won't install, and can re-check a few repositories by id.
  - Code that imports a folder above its package by name (`from app.api import x` inside `claude-tooling/app/api/`) is imported the way the project runs it, with that folder's parent on the path.
  - A check that stops because the changed code won't import suggests installing dependencies only when a package is missing; otherwise it names the error in your code, and says when the old version doesn't import either. In semantic-link-labs, the old helpers file already had a syntax error.
  - HELD after running nothing now says so: "llmproof could not run the changed function, so nothing was checked".
  - `realrepos.py` setup has a 12-minute budget. A dependency build that hung once used a job's whole 30 minutes and left no result.
- The results of the 20 are in `benchmarks/README.md`.
- **JavaScript and TypeScript.** llmproof checks changed `.js`, `.mjs`, `.cjs`, `.ts`, `.mts` and `.cts` files in your project's own Node (22.18 or later, which runs TypeScript as-is).
  - **What it finds:** behaviour changes in exported functions, classes, methods and static methods, in ES modules and CommonJS; and crashes in new functions whose parameters have TypeScript or JSDoc types.
  - **Its inputs:** your types, the numbers the code compares against, literal calls in your tests, and values the intent names.
  - **Its tests:** `node:test` files, each run twice on your code and once on the old code.
  - **The harness** (`_jsharness.mjs`) uses only Node's own modules, refuses network connections, caps its memory, and never turns text into code.
- From a security review:
  - **Secrets out of reports.** A secret-looking value your code returns is shown as `<redacted>` in every report: terminal, JSON, pull-request comment, artifact and agent reply. The local test file keeps the real value.
  - **No trust in a committed cache.** A planted-bug cache that git tracks is never read, since a commit could plant "caught" results in it. `.llmproof/` gets a `.gitignore`, and llmproof refuses it when it is a symbolic link.
  - **No writes outside the export folder on Windows.** A git file name holding `\` or `:` can't climb out of the folder the base version is copied to.
  - **A memory cap** for the process that calls your functions: half the machine's memory by default, set with `--memory`. On Windows it is a job object; on Linux it is `RLIMIT_AS`.
  - **A tighter network block.** UDP sends and `gethostbyname` are refused too, and only real loopback addresses count as local, so `127.attacker.example` does not.
  - **A wider secret filter** for the environment: a variable is hidden when its value looks like a credential, whatever it is called.
  - **No writes through symbolic links** by `llmproof install`.
  - **Pinned actions.** Every third-party action is pinned to a commit, and a test enforces it. The comment job edits only its own comments.
- `llmproof demo` runs the whole loop on a bundled project, with no API key and no network.
- `llmproof mcp` is a Model Context Protocol server for coding agents.
- `llmproof hook` is a Claude Code Stop hook: the agent can't finish while llmproof has proof.
- **Faster, from a run on llmshift** (llmproof's sister project):
  - **Where the time went.** Every report ends with a line such as `time: inputs 43.7s, baseline 304.0s, replay 167.3s, planted bugs 33.8s, checks 11.5s, other 38.0s`. It is in the JSON too.
  - **Replay before the suite.** Each planted bug runs on the inputs first. One that changes no result can never become a finding, so your tests never run against it: 17 of the 40 on llmshift.
  - **Only the tests that matter.** llmproof keeps a map of which test reached which of your files (`.llmproof/cache/reach.json`), and the next run traces only the tests that reached the changed files, plus test files that are new or edited. The map is kept per test, not per file: on llmshift, 33 of 34 test files hold some test that reaches the change.
  - **Switched modules.** All of a file's planted bugs go into one module, where each mutated function's body is picked by a flag. A few processes, about one per worker, replay them and run your tests against them, instead of one process each. A bug that survives runs again in a process of its own before it counts.
  - **Idle workers share a planted bug's tests** when fewer bugs are waiting than there are workers.
  - **`--budget SECONDS`:** stop after that long, or once there are `--max-findings` proofs, and say how many planted bugs were left unchecked.
- **Findings that hold everywhere.** When a changed line asks which system it runs on (`os.name`, `sys.platform`, `platform.system()`), the finding says "on Windows, your tests would not notice", and its test runs only on that system. Of the planted bugs one test catches, the report leads with one that slips past on every system.
- **Big branches over several runs.** A run checks up to `--max-functions` changed functions; the next run on the same code picks up where it stopped and lists everything found so far. So does a run that `--budget` cut short. The progress is in `.llmproof/session.sqlite`; `--fresh` starts over.
- **Past findings first.** Each finding is kept with the input that broke the code, and every later run tries those inputs first. `llmproof replay` runs earlier findings' tests again and says which still fail.
- **Your team's bugs.** `[[tool.llmproof.operators]]` in `pyproject.toml` lists bugs to plant (`find`, `replace`, `why`), ahead of llmproof's own.
- **Objects made the way your code makes them.** Where a class can't be built from its type hints, llmproof uses its factory methods, calls to it in your tests, or your functions that return one. unifi-mcp-server's `ControllerRegistry` was the case that needed it.
- **SARIF** for GitHub code scanning: `--sarif-out FILE`, `llmproof render --sarif`, and `sarif: "true"` in the comment action.
- `llmproof browse` pages through the last check's findings: read a test, run it, move on.
- **The session's score.** When a coding agent finishes, the Claude Code hook tells you what llmproof caught along the way: "llmproof caught 3 bugs in this session; the agent fixed all 3." `llmproof badge` prints a "proof-checked" README badge (`--stats` adds what it caught).
- **`--min-score PERCENT`** fails `check`, and even `review`, when your tests catch fewer than that share of the planted bugs that change a result: a mutation-score gate on the changed lines. llmproof's own pull requests must reach 80%.
- **Release files you can trace.** Each wheel and source archive carries PEP 740 attestations on PyPI and GitHub build provenance, with a CycloneDX bill of materials; `gh attestation verify <file> --repo DeChuks-hub/llmproof` checks one.
- **Property tests** (Hypothesis) on the diff parser, the guard on file names from git, the recipes that carry values into tests, and the input plans. Names Windows reads as devices (`CON`, `nul.py`) are no longer written when the old version is exported.
- **`--deep`:** CrossHair proposes the inputs each path of a changed function waits for (`if n * 7 + 3 == 700003`), and llmproof judges them like any other input. Install it with `pip install "llmproof[deep]"`.
- **From the SWE-bench pilot and the proof gallery:**
  - **Compiled packages.** The old version of a package with compiled parts (scikit-learn, matplotlib) couldn't be imported from a copy of the base commit. It now runs where the package is installed, with the changed files swapped back to their old text, and each proof's test is checked against it the same way.
  - **Replay where a bug can show.** A planted bug is replayed only on its own function and the changed functions that call it. On llmshift, replay used to take longer than the planted bugs' test runs.
  - **No crash on an object built empty.** Command handlers "crashed" on `argparse.Namespace()`, which argparse never passes them. Such errors are now set aside, as a missing key in a made-up dict already was.
  - **No inherited controls.** A run inside a test suite llmproof is checking (its own) inherited the outer run's `LLMPROOF_SELECT`, so every inner test was deselected and planted bugs looked unnoticed. llmproof's controls are now set for each process it starts, never inherited.
  - **No crash on an object waiting for its setup step.** A method "crashed" on `self.client`, which `__init__` leaves as `None` and the app's setup step fills in before the method is ever called. Such errors are set aside too.
  - **No proof built on a made-up object.** "No test covers this change" came with a test that pinned an `AttributeError` on an empty `argparse.Namespace()`. It caught the planted bug, but no one would keep it. Such inputs are no longer used as proof; with no other input to show the bug, nothing is reported.
- **Long test runs split across workers.** The run of your tests that maps which test reaches which changed line is split across the workers (`--jobs`) when it is long enough to pay for the extra start-ups. Each worker collects the same tests and keeps its share: whole files, balanced by how long each test took last time.
- **Each planted bug is replayed only where it can show.** While your code runs on its inputs, llmproof records which changed lines each call runs. On Python 3.12+ this uses `sys.monitoring` and costs next to nothing. A planted bug is then replayed only on the inputs that run its line, since no other input can see it. A bug in a default value or a decorator, which runs when the function is defined, is still replayed on every input.
- **No temporary folders left behind.** Test and benchmark runs had left 114,046 `llmproof-*` folders in the temporary folder. The processes a check starts now keep their temporary files inside its workspace, so a nested run's folders go with it. Removing the workspace never follows a link or junction out of it, clears read-only flags and retries files another program holds; what it still can't remove is reported. A live run's folder holds a lock that dies with it, each check sweeps a few abandoned ones (a day old, yours, unlocked), and `llmproof clean` sweeps them all. The sweep only removes folders llmproof made for a check, never a folder of yours that shares the `llmproof-` prefix, nor one kept with `--keep`.
- **A VS Code extension** (`vscode/`). **llmproof: Check this change** runs `llmproof check` and shows each finding as a problem at its suspect line: an error for a behaviour change, a crash or a wrong return type, a warning for a test gap. A quick fix opens the test that proves it, and the status bar shows the verdict. It works only in trusted workspaces, and the program it runs comes only from your own settings. It starts llmproof without a shell, and reads results as data. Not on the Marketplace yet.
- **Fault injection.** When a changed function calls something that fails in ordinary use (`open`, `Path.read_text`, `json.loads`, `os` and `shutil` file calls, `subprocess.run`, `requests`, `urlopen`), llmproof makes that call fail in both versions, raised the way the real call fails: `FileNotFoundError`, `json.JSONDecodeError`, `URLError`, requests' `ConnectionError`. It uses inputs on which the two versions agree when nothing fails, so a difference is a change in how the failure is handled, such as a dropped `try/except`. Raising what the real call raises keeps a narrower `except` that still catches the real failure from being reported. The proof makes the same failure happen with `unittest.mock.patch`.
- **Go.** For changed Go functions whose parameters are built-in types (and slices and string-keyed maps of them), llmproof compares old against new behaviour, and finds runtime panics in new functions. A small reader of its own (`_goparse.go`, Go's own parser only) finds the changed functions. The calls go through a test file that joins the package only for the run (`go test -overlay`), so nothing is written into your folders, and Go downloads nothing (`GOPROXY=off`, `GOTOOLCHAIN=local`). Each finding is a `_test.go` file, run the same way. `--go` picks the toolchain.
- **Stateful checks for classes.** For each class with a changed method, llmproof calls short sequences of methods on one object, old version against new:
  - It uses the changed methods, plus the class's other public methods, for which it makes inputs of its own.
  - Every pattern of two or three calls with a changed method first or second is tried. Each call prefers an input that reuses a value an earlier call used.
  - Each call uses an input on which its method, alone on a fresh object, behaves as before. A difference is reported only after it repeats.
  - It shows a change that lives in what earlier calls left in the object. The first case: a cache that `put` stopped clearing, which no single call shows. The proof makes the calls and asserts the old result of the last one.
  - The report's time line gains a "sequences" phase.
- **Proofs checked side by side.** Each test-gap proof still runs against its planted bug, and each other bug it may catch, in a fresh process of its own. Those runs now go side by side across the workers, not one after another.
- **Where the time went, in more detail.** Setup (git, the targets, the workspace), making the planted bugs, and cleaning up now have phases of their own in the report's time line.
- **"No test runs this line" says which tests it means** when not all of yours ran: the ones you named with `--tests`, or the files that import the changed modules when your whole suite outran `--suite-timeout`. In the proof gallery, a test outside the files that ran did run such a line.
- **A hang is caught in seconds.** With a planted bug in place, each of your tests gets ten times what it took last time (at least 5 s), instead of a limit for the whole run. On llmshift, a planted bug that made one test hang held its run for 296 s; that test now stops after 5 s, and the bug counts as caught. Free workers are also shared evenly by the planted bugs still waiting: two survivors that reached the end of the queue together used to get three workers and none.
- **Each run's temporary files go when it ends**, in the worker that ran it, while the others keep working. Cleaning up at the end took a minute on llmshift's edit, after the temporary-folder fix had moved every run's pytest folders into the workspace. Removing a folder also lists it once, instead of asking about each file.
- **A false-alarm corpus.** `tests/false_alarms/` keeps every false alarm llmproof has raised as a small project, with the only findings llmproof may report there, and every CI run checks each one with llmproof's default settings.
- **No proof pins a crash.** The corpus found three proofs that "no test covers this change" which caught their planted bug only by pinning a crash: an argument error from the `**kwargs` llmproof leaves empty, an `AttributeError` on an object before its setup step, and a `KeyError` the same run reported as a crash. A test for a gap in your tests now catches the bug only on an input where your code returns or raises on purpose (`code_for('gold')`, not `code_for('hello')`).
- **Limits on what a run can do.** Your test runs now have the harness's memory cap. On Windows each run is a job object, which caps its processes (256) and ends every one still running when the run ends, times out or is stopped; on Linux the caps are `RLIMIT_AS` and `RLIMIT_NPROC`, and a run ends its process group and any process still carrying its token, such as a server a test started in a session of its own. A process's output is read as it comes, keeping the last 64 KB. Ctrl+C stops every run at once.
- **No secret reaches the version checks.** `go version` and `node --version` got your whole environment; they get the scrubbed one now, like everything else llmproof starts.
- **A workspace can't pass options to llmproof** through the VS Code extension: `llmproof.args` is read only from your own settings, since a repository's `.vscode/settings.json` could pass `--keep-env GITHUB_TOKEN`. A workspace names its base with `llmproof.base` instead.
- **No writes through a link in `.llmproof/`.** A folder that is, or holds anywhere inside it, a symbolic link or a Windows junction is refused (a check for symbolic links missed junctions), and each file llmproof writes there replaces whatever stands at its name instead of writing through it. The hook writes its state the same way.
- **Text from the project can't mark up a report.** The pull-request comment used a finding's title, its labels, the reason a check stopped and the base as they came; from a report a stranger's pull request wrote, they could add links, images or HTML to the bot's comment. Titles and labels are now llmproof's own words and the rest go in code spans. The test's file name, in the folded summary's HTML, where backticks make no code span, is escaped as HTML; and a comment too long for GitHub is cut at a line's end, so no code span is left open. The terminal shows each value on one line with control characters made visible, and in GitHub Actions' log, workflow commands are stopped while the report prints.
- **Stray requests stay on this machine.** Every process a run starts gets `HTTP_PROXY`, `HTTPS_PROXY` and `ALL_PROXY` pointing at a proxy of llmproof's own (this machine itself left out), and Node's `NODE_USE_ENV_PROXY`. The proxy listens on a free port of this machine while the check runs and answers every request with `403 network blocked by llmproof`. So `curl`, `pip`, `git`, Go's HTTP client and Node's `fetch`, started by a test, fail here at once: they used to look the name up and go. (A first version pointed them at port 9, where nothing listens: Windows took two seconds to refuse each request, and a discard server listening there would have kept requests waiting.)
- **A committed history can't fake a badge.** `llmproof stats` and `llmproof badge --stats` ignore a `.llmproof/history.jsonl` that git tracks, read the rest line by line as checked data (a damaged line used to stop the command with a traceback), and skip a file far bigger than llmproof writes. The VS Code extension shows `.llmproof/last.json` only when git doesn't track it.
- **`llmproof install` is safe to run again, and `llmproof uninstall` undoes it.** Each file is written whole or not at all, keeps its permissions, and is backed up to `.llmproof/backups` before llmproof first changes it. Running install again changes nothing (for aider, it used to fail), it never gives anything more permissions, and it never writes through a junction. `uninstall` takes out llmproof's entries and nothing else.
- **`browse` runs tests only from a real findings folder.** A `.llmproof/findings` that is a link or a junction is refused: `browse` used to run whatever test the link pointed at. `browse` and `watch` print the project's text as plain text, as `check` does.
- **The VS Code extension's build tools are pinned exactly,** and its package holds only the compiled extension, its manifest and its README.
- **More checks in CI:** ruff and mypy; coverage; the release files built twice and compared, `twine check --strict`, and what they hold; `go vet` and `govulncheck` on llmproof's Go reader. A `full` workflow, started by hand, runs Python 3.9 to 3.15 on Linux, 3.9 and 3.13 on Windows, 3.13 on macOS, and the suite five times in random order with warnings as errors.
- **The hook can't keep an agent forever, nor waiting.** It lets the agent stop after sending it back three times in a row, and `LLMPROOF_HOOK=off` switches it off. It waits 10 seconds at most (`--budget`): the check runs in a process of its own and goes on after the agent stops. Its proof then wakes the agent through `llmproof hook --wake`, the hook's second entry, which Claude Code runs in the background (`asyncRewake`), or reaches it the next time it stops. `llmproof install claude` and the plugin set up both entries. The hook used to search for 60 seconds while the agent waited, and longer when a project's own tests were slow. MCP replies hold 1 MB at most, and begin by saying that the project's text in them is data, not instructions.
