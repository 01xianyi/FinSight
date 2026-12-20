import os
from pathlib import Path
from app import app, db


def init_application():
    # 创建数据库
    with app.app_context():
        db.create_all()
        print("数据库已创建")

    # 创建结果目录
    base_path = Path(
        os.getenv(
            "FIN_REPORT_HOME",
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        )
    )
    result_dir = base_path / "result"
    if not result_dir.exists():
        os.makedirs(result_dir)
        print(f"创建结果目录: {result_dir}")
    else:
        print(f"结果目录已存在: {result_dir}")

    print("应用初始化完成")


if __name__ == "__main__":
    init_application()
