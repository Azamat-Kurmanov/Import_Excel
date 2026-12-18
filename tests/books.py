"""Маленькие книги Excel для тестов."""
import openpyxl


def make_book(path, *sheets):
    """sheets: (имя, {адрес: значение})"""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, cells in sheets:
        ws = wb.create_sheet(name)
        for ref, v in cells.items():
            ws[ref] = v
    wb.properties.title = str(path)  # одинаковые листы в разных файлах не должны давать одинаковый файл
    wb.save(path)
    return path
