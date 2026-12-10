# Objective-C++ dispatch

Rule: `misc-no-recursion`. Tool: LLVM 23.1.7. Scope: Objective-C++ translation units and headers.
C and C++ retain this check. Other clang-tidy checks retain their scope and severity.
The exception expires with the LLVM version; updates restore the check before a fresh audit.

`Probe` calls `visit` only when the target's exact runtime class is `Leaf`.
`Leaf.visit` returns directly. No execution recurses.
Clang accepts this program; its runtime exits 0. The isolated check crashes in `NoRecursionCheck::handleSCC` with signal 11.

```objc
extern "C" Class object_getClass(id);
extern "C" id class_createInstance(Class, unsigned long);
extern "C" id object_dispose(id);

__attribute__((objc_root_class))
@interface Probe {
    Class isa;
}
+ (Class)class;
+ (id)new;
- (int)visit:(Probe*)target;
@end

@interface Leaf : Probe
@end

@implementation Probe
+ (Class)class { return self; }
+ (id)new { return class_createInstance(self, 0); }
- (int)visit:(Probe*)target
{
    if (object_getClass(target) == [Leaf class]) {
        return [target visit:nullptr];
    }
    return 0;
}
@end

@implementation Leaf
- (int)visit:(Probe*)target
{
    (void)target;
    return 1;
}
@end

auto main() -> int
{
    Probe* root = [Probe new];
    Leaf* leaf = [Leaf new];
    int result = [root visit:leaf];
    object_dispose(root);
    object_dispose(leaf);
    return result == 1 ? 0 : 1;
}
```

Save the code as `.work/dispatch.mm`. Reproduce on macOS:

```sh
sdk=$(xcrun --show-sdk-path)
clang++ -std=c++2c -isysroot "$sdk" -mmacosx-version-min=14.0 .work/dispatch.mm -lobjc -o .work/dispatch
.work/dispatch
clang-tidy .work/dispatch.mm --checks=-*,misc-no-recursion --warnings-as-errors='*' -- -std=c++2c -isysroot "$sdk" -mmacosx-version-min=14.0
```

Evidence: `.work/no-recursion-dynamic-verdict.json`, compiler/runtime logs, and the native check's stack dump.
The real-engine guard retains C++ recursion findings and requires Objective-C++ analysis to finish with every remaining check.
