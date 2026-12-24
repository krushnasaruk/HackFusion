"use client";

import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "./api";
import { useAuth } from "./auth";
import { shortCategory } from "./format";
import type {
  CategoryItem,
  CategoryListResponse,
  DepartmentItem,
  DepartmentListResponse,
} from "./types";

/** Departments and complaint types, so staff pages can show names in place of codes. */
export function useMasterLists() {
  const { session, logout } = useAuth();
  const token = session?.accessToken;
  const [departments, setDepartments] = useState<DepartmentItem[]>([]);
  const [categories, setCategories] = useState<CategoryItem[]>([]);

  useEffect(() => {
    if (!token) return;
    let active = true;
    const options = { token, onUnauthorized: logout };
    // Names are a convenience: if a list fails to load, pages fall back to the code.
    apiFetch<DepartmentListResponse>("/departments?limit=200", options)
      .then((res) => active && setDepartments(res.items))
      .catch(() => undefined);
    apiFetch<CategoryListResponse>("/categories?limit=200", options)
      .then((res) => active && setCategories(res.items))
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [token, logout]);

  const departmentName = useCallback(
    (code: string | null | undefined) =>
      code
        ? (departments.find((d) => d.department_code === code)?.department_name ?? code.toUpperCase())
        : null,
    [departments],
  );
  const categoryName = useCallback(
    (code: string, fallback = code.toUpperCase()) => {
      const name = categories.find((c) => c.category_code === code)?.category_name;
      return shortCategory(name ?? fallback);
    },
    [categories],
  );

  return { departments, categories, departmentName, categoryName };
}
