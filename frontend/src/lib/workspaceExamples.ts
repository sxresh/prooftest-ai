// Deliberate boundary bug for the guided exercise. Never executed automatically.
export const discountExamples: Record<string,string> = {
  Python: "price = int(input())\nprint(price - 10 if price >= 100 else price)",
  Java: `public class Main {
    public static void main(String[] args) {
        int price = new java.util.Scanner(System.in).nextInt();
        System.out.println(price >= 100 ? price - 10 : price);
    }
}`,
  C: `#include <stdio.h>
int main(void) {
    int price;
    if (scanf("%d", &price) != 1) return 1;
    printf("%d", price >= 100 ? price - 10 : price);
    return 0;
}`,
  "C++": `#include <iostream>
int main() {
    int price;
    std::cin >> price;
    std::cout << (price >= 100 ? price - 10 : price);
}`,
  Go: `package main
import "fmt"
func main() {
    var price int
    fmt.Scan(&price)
    if price >= 100 { price -= 10 }
    fmt.Println(price)
}`,
  JavaScript: 'const price = Number(require("fs").readFileSync(0, "utf8"));\nconsole.log(price >= 100 ? price - 10 : price);',
  TypeScript: 'const price: number = Number(require("fs").readFileSync(0, "utf8"));\nconsole.log(price >= 100 ? price - 10 : price);',
};
