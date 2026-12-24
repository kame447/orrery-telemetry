### Linux で、Mail の引っ越しの確認がいつも止まる不具合を直す

デスクトップの Linux では、持ち主の番号が混ざった補助のプロセス（`fusermount3` など）がいつも動いています。Mail の引っ越しの前の確認は、それを見つけると「The process table cannot be inspected」と出して止まっていました。引数が読めて、この環境の Mail でも Dashboard でもないと分かる物は、飛ばすようにしました。引数が読めない物と、持ち主の分からない Mail や Dashboard がある時は、今まで通り止まります。
