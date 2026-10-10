-- 自动生成的数据库 Schema

CREATE TABLE sales (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        month TEXT NOT NULL,
        product_name TEXT NOT NULL,
        region TEXT NOT NULL,
        salesperson TEXT NOT NULL,
        amount REAL NOT NULL,
        quantity INTEGER NOT NULL,
        status TEXT NOT NULL
    );

CREATE TABLE employees (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        department TEXT NOT NULL,
        position TEXT NOT NULL,
        hire_date TEXT NOT NULL,
        salary REAL NOT NULL
    );

